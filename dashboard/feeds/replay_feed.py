"""ReplayFeed: plays historical 1m bars (parquet or CSV) as synthetic trade
ticks at 1x-60x, so replay goes through exactly the same BarBuilder -> Engine
path as live data.

Each 1m bar becomes 4 ticks at :00, :15, :30, :45: open, then low and high
(low first on an up bar, high first on a down bar), then close. Volume is
split across the ticks. The rebuilt bars equal the source bars exactly.
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pandas as pd

from .base import ConnStatus, Feed, OnClock, OnTick, Tick, in_maintenance

ET = "America/New_York"
TICK_OFFSETS = (0, 15, 30, 45)


def load_bars(path: str | Path) -> pd.DataFrame:
    """Read nq_1m.parquet (DateTime_ET, Open, High, Low, Close, Volume) or a CSV
    with the same columns. Returns ET-indexed lowercase OHLCV."""
    path = Path(path)
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    cols = {c.lower(): c for c in df.columns}
    tcol = next((cols[c] for c in ("datetime_et", "datetime", "timestamp", "time", "ts") if c in cols), None)
    if tcol is None:
        raise ValueError(f"{path}: no timestamp column")
    idx = pd.DatetimeIndex(pd.to_datetime(df[tcol]))
    idx = idx.tz_localize(ET, ambiguous="NaT", nonexistent="NaT") if idx.tz is None else idx.tz_convert(ET)
    out = pd.DataFrame({k: df[cols[k]].to_numpy() for k in ("open", "high", "low", "close")}, index=idx)
    out["volume"] = df[cols["volume"]].to_numpy().astype(np.int64) if "volume" in cols else 0
    out = out[out.index.notna()]
    out = out[~out.index.duplicated(keep="last")].sort_index()
    out.index.name = "ts"
    return out


def day_window(date) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Trading day `date` = [date-1 18:00, date 17:00) ET."""
    d = pd.Timestamp(date).normalize()
    return (pd.Timestamp(d - pd.Timedelta(days=1)).tz_localize(ET) + pd.Timedelta(hours=18),
            pd.Timestamp(d).tz_localize(ET) + pd.Timedelta(hours=17))


def bar_ticks(ts: pd.Timestamp, o: float, h: float, l: float, c: float, v: int) -> list[Tick]:
    path = (o, l, h, c) if c >= o else (o, h, l, c)
    n = len(path)
    vols = [v // n] * n
    vols[-1] += v - sum(vols)
    return [Tick(ts + pd.Timedelta(seconds=s), float(p), int(q)) for s, p, q in zip(TICK_OFFSETS, path, vols)]


class ReplayFeed(Feed):
    mode = "replay"

    def __init__(self, path: str | Path, date, speed: float = 30.0, start: str | None = None,
                 grace_s: float = 2.0, bars: pd.DataFrame | None = None, realtime: bool = True):
        super().__init__()
        self.path = Path(path)
        self.date = pd.Timestamp(date).normalize()
        self.speed = float(speed)
        self.grace = pd.Timedelta(seconds=grace_s)
        self.realtime = realtime
        self.paused = False
        self.sim_now: pd.Timestamp | None = None
        self._all = bars if bars is not None else load_bars(self.path)
        w0, w1 = day_window(self.date)
        self.window = (w0, w1)
        self.start = w0
        if start:
            hh, mm = map(int, start.split(":"))
            s = self.date.tz_localize(ET) + pd.Timedelta(hours=hh, minutes=mm)
            if s >= w1:
                s -= pd.Timedelta(days=1)
            self.start = max(w0, s)
        day = self._all.loc[(self._all.index >= w0) & (self._all.index < w1)]
        if day.empty:
            raise ValueError(f"no bars for trading day {self.date.date()} in {self.path}")
        self.day = day
        self.stream = day[day.index >= self.start]
        self.status = ConnStatus("amber", f"replay {self.date.date()} ready")

    def backfill(self, days: int) -> pd.DataFrame:
        """`days` full trading days before the replay day, plus any bars of the
        replay day before the chosen start time."""
        hist = self._all.loc[self._all.index < self.window[0]]
        if not hist.empty:
            td = (hist.index + pd.Timedelta(hours=6)).normalize()
            keep = td.unique()[-days:]
            hist = hist[td.isin(keep)]
        pre = self.day[self.day.index < self.start]
        return pd.concat([hist, pre])

    def run(self, on_tick: OnTick, on_clock: OnClock) -> None:
        self.status = ConnStatus("green", f"replay {self.date.date()} @ {self.speed:g}x", self.now())
        prev_sim: pd.Timestamp | None = None
        arr = self.stream
        for ts, o, h, l, c, v in zip(arr.index, arr["open"].to_numpy(), arr["high"].to_numpy(),
                                     arr["low"].to_numpy(), arr["close"].to_numpy(), arr["volume"].to_numpy()):
            if in_maintenance(ts):
                continue
            for t in bar_ticks(ts, o, h, l, c, int(v)):
                if not self._pace(prev_sim, t.ts):
                    return
                prev_sim = t.ts
                on_tick(t)
            close_at = ts + pd.Timedelta(minutes=1) + self.grace
            if not self._pace(prev_sim, close_at):
                return
            prev_sim = close_at
            on_clock(close_at)
        self.status = ConnStatus("amber", f"replay {self.date.date()} finished", self.now())

    def _pace(self, prev: pd.Timestamp | None, nxt: pd.Timestamp) -> bool:
        """Sleep the scaled sim-time gap (gaps longer than 2 min are skipped)."""
        while self.paused and not self.stopped:
            time.sleep(0.1)
        if self.stopped:
            self.status = ConnStatus("amber", "replay stopped", self.now())
            return False
        if self.realtime and prev is not None:
            dt = (nxt - prev).total_seconds()
            if 0 < dt <= 120:
                deadline = time.monotonic() + dt / max(self.speed, 0.1)
                while time.monotonic() < deadline:
                    if self.stopped:
                        return False
                    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        self.sim_now = nxt
        return True

    def now(self) -> pd.Timestamp:
        return self.sim_now if self.sim_now is not None else pd.Timestamp.now(tz=ET)
