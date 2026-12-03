"""Engine: runs on every closed 1m bar and publishes one immutable State.

Per close:
  1. append the bar to the store
  2. analyze() the last `max_bars_1m` 1m bars and scan() the newest bar
  3. if a 5m bucket just closed, resample the ring buffer (closed 5m buckets
     only), analyze() it and scan() the newest 5m bar
  4. build levels, the status card and the State, then swap it in atomically

Signals are found by scanning only the tail of the analysed frame and keeping
rows stamped with the newest bar, so the per-bar cost stays small and every
signal is decided from bars that were closed at the time.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable

import pandas as pd

from pattern_engine import analyze, scan
from pattern_engine import regime as rg

from .feeds.base import Bar
from .store import BarStore, trade_day
from . import status as status_mod

ET = "America/New_York"
FIVE = pd.Timedelta(minutes=5)
ONE = pd.Timedelta(minutes=1)
SIG_COLS = ["time", "setup", "side", "order", "entry", "stop", "target", "target_level",
            "planned_r", "risk_pts", "regime", "location", "trigger"]


@dataclass(frozen=True)
class State:
    seq: int = 0
    ts: pd.Timestamp | None = None            # last CLOSED 1m bar (bar start time)
    last_price: float | None = None
    regime_1m: str | None = None
    regime_5m: str | None = None
    regime_1m_why: str = ""
    regime_5m_why: str = ""
    allowed_setups: tuple = ()
    signals: tuple = ()                        # today's signals, both TFs, oldest first
    new_signals: tuple = ()                    # signals fired on this close
    levels: tuple = ()                         # dicts: name, kind, price | lo/hi, tf, ...
    card: dict = field(default_factory=dict)
    card_help: dict = field(default_factory=dict)
    noise: dict | None = None
    challenge: dict | None = None
    news: dict | None = None
    alerts: tuple = ()
    frame_1m: pd.DataFrame | None = None       # analysed 1m window (chart reads the tail)
    frame_5m: pd.DataFrame | None = None       # analysed closed 5m bars
    vwap: pd.DataFrame | None = None           # today's session/RTH VWAP + bands
    engine_ms: float = 0.0

    def compare_view(self) -> dict:
        """Everything except timings and big frames, for equality checks."""
        d = {k: getattr(self, k) for k in self.__dataclass_fields__
             if k not in ("engine_ms", "frame_1m", "frame_5m", "seq")}
        d["last_row_1m"] = None if self.frame_1m is None else self.frame_1m.iloc[-1].to_dict()
        d["last_row_5m"] = None if self.frame_5m is None or self.frame_5m.empty else self.frame_5m.iloc[-1].to_dict()
        return d


def resample_5m(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    agg = df.resample("5min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return agg.dropna(subset=["open"])


def five_min_cutoff(last_ts: pd.Timestamp) -> pd.Timestamp:
    """End of the last fully closed 5m bucket, given the newest closed 1m bar."""
    b = last_ts.floor("5min")
    return b + FIVE if (last_ts + ONE) >= b + FIVE else b


def _why(row: pd.Series, tf: str) -> str:
    if row is None or pd.isna(row.get("adx")):
        return f"{tf}: warming up"
    c = row["close"]
    kc = ("above Keltner" if c > row["kc_upper"] else "below Keltner" if c < row["kc_lower"]
          else "inside Keltner")
    rising = " rising" if bool(row.get("adx_rising")) else ""
    return f"{tf} ADX {row['adx']:.0f}{rising}, {kc}, EMA21 crosses(12) {int(row['ema_crosses_12'])}"


class Engine:
    def __init__(self, cfg: dict, store: BarStore, news_events: Iterable | None = None,
                 on_state: Callable[[State], None] | None = None, extras: list | None = None):
        self.cfg = cfg
        e = cfg.get("engine", {})
        self.max_bars = int(e.get("max_bars_1m", 3000))
        self.scan_tail = int(e.get("scan_tail", 30))
        self.reg1 = e.get("regime_1m") or {}
        self.reg5 = e.get("regime_5m") or {}
        self.store = store
        if isinstance(news_events, pd.DataFrame):
            self.news_df = news_events
            news_events = list(news_events["ts"])
        else:
            self.news_df = pd.DataFrame({"ts": pd.DatetimeIndex([pd.Timestamp(t) for t in (news_events or [])]),
                                         "name": "release", "impact": "high"})
        self.news_events = sorted(pd.Timestamp(t) for t in (news_events or []))
        self.on_state = on_state
        if extras is None:
            from . import levels_extra, noise
            from . import news as news_mod
            extras = [noise.extra, levels_extra.extra,
                      lambda eng, st: {"news": news_mod.from_cfg(eng.cfg, st.ts + ONE, eng.news_df)}]
        self.extras = extras                   # callables(engine, state) -> dict of State updates
        self._state = State()
        self._lock = threading.Lock()
        self._seq = 0
        self._sig_log: list[dict] = []
        self._cut5: pd.Timestamp | None = None
        self._a5: pd.DataFrame | None = None

    # ------------------------------------------------------------ public
    @property
    def state(self) -> State:
        return self._state                      # reference read is atomic

    def backfill(self, df: pd.DataFrame) -> State | None:
        """Load history, then scan today's already-closed bars so the signal
        log is complete. Publishes one State."""
        self.store.extend(df)
        if len(self.store) == 0:
            return None
        return self._step(history_scan=True)

    def on_bar(self, bar: Bar) -> State:
        self.store.append(bar)
        return self._step()

    def news_in(self, start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
        return [t for t in self.news_events if start - pd.Timedelta(hours=1) <= t <= end + pd.Timedelta(hours=1)]

    # ------------------------------------------------------------ internals
    def _signals(self, frame: pd.DataFrame, tf: str, full: bool, since: pd.Timestamp | None) -> list[dict]:
        if frame is None or len(frame) < 3:
            return []
        if full:
            sigs = scan(frame)
            if since is not None:
                sigs = sigs[sigs["time"] >= since]
        else:
            sigs = scan(frame.tail(self.scan_tail))
            sigs = sigs[sigs["time"] == frame.index[-1]]
        step = FIVE if tf == "5m" else ONE
        out = []
        for s in sigs.to_dict("records"):
            s["tf"] = tf
            s["known_at"] = s["time"] + step   # the bar's close
            out.append(s)
        if not sigs.empty:
            self.store.save_signals(tf, sigs)
        return out

    def _step(self, history_scan: bool = False) -> State:
        t0 = time.perf_counter()
        full = self.store.frame()
        last_ts = full.index[-1]
        today = trade_day(last_ts)
        day_start = pd.Timestamp(today - pd.Timedelta(hours=6)).tz_localize(ET)

        w1 = full.iloc[-self.max_bars:]
        news = self.news_in(w1.index[0], last_ts)
        a1 = analyze(w1, news, regime_kw=self.reg1)
        new = self._signals(a1, "1m", history_scan, day_start)

        cut = five_min_cutoff(last_ts)
        if cut != self._cut5 or history_scan:
            closed = full[full.index < cut]
            b5 = resample_5m(closed)
            if len(b5) >= 30:
                self._a5 = analyze(b5, self.news_in(b5.index[0], cut), regime_kw=self.reg5)
                new += self._signals(self._a5, "5m", history_scan, day_start)
            self._cut5 = cut
        a5 = self._a5

        if history_scan:
            self._sig_log = sorted(new, key=lambda s: s["known_at"])
        else:
            self._sig_log.extend(sorted(new, key=lambda s: s["known_at"]))
        self._sig_log = [s for s in self._sig_log if s["known_at"] > day_start]

        r1 = a1.iloc[-1]
        r5 = a5.iloc[-1] if a5 is not None and len(a5) else None
        reg1 = r1["regime"] if pd.notna(r1["regime"]) else None
        reg5 = r5["regime"] if r5 is not None and pd.notna(r5["regime"]) else None
        primary = reg5 or reg1
        allowed = tuple(sorted(rg.ALLOWED_SETUPS.get(primary, set()))) if primary else ()

        levels = tuple(status_mod.base_levels(a1, a5))
        self._seq += 1
        st = State(
            seq=self._seq, ts=last_ts, last_price=float(r1["close"]),
            regime_1m=reg1, regime_5m=reg5,
            regime_1m_why=_why(r1, "1m"), regime_5m_why=_why(r5, "5m"),
            allowed_setups=allowed, signals=tuple(self._sig_log),
            new_signals=tuple(new if not history_scan else []), levels=levels,
            frame_1m=a1, frame_5m=a5,
        )
        for extra in self.extras:
            upd = extra(self, st)
            if upd:
                st = replace(st, **upd)
        card, help_ = status_mod.build_card(st, self.cfg)
        st = replace(st, card=card, card_help=help_, engine_ms=(time.perf_counter() - t0) * 1000)
        with self._lock:
            self._state = st
        if self.on_state:
            self.on_state(st)
        return st
