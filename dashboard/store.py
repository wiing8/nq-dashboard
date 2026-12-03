"""BarStore: SQLite persistence + in-memory ring buffer of the last N trading
days of closed 1m bars. Also persists signals."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pandas as pd

from .feeds.base import Bar

ET = "America/New_York"
COLS = ["open", "high", "low", "close", "volume"]


def trade_day(ts: pd.Timestamp) -> pd.Timestamp:
    return (ts + pd.Timedelta(hours=6)).normalize().tz_localize(None)


class BarStore:
    def __init__(self, db_path: str | Path = ":memory:", contract: str = "NQ", history_days: int = 5):
        self.contract = contract
        self.history_days = history_days
        self._lock = threading.Lock()
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS bars (contract TEXT, ts INTEGER, open REAL, high REAL, low REAL,
                close REAL, volume INTEGER, PRIMARY KEY (contract, ts));
            CREATE TABLE IF NOT EXISTS signals (contract TEXT, tf TEXT, time INTEGER, setup TEXT, side TEXT,
                ord TEXT, entry REAL, stop REAL, target REAL, target_level TEXT, planned_r REAL, risk_pts REAL,
                regime TEXT, location TEXT, trig TEXT, PRIMARY KEY (contract, tf, time, setup, side));
            CREATE TABLE IF NOT EXISTS alerts (contract TEXT, ts INTEGER, kind TEXT, level TEXT, msg TEXT);
            CREATE TABLE IF NOT EXISTS journal (contract TEXT, id TEXT PRIMARY KEY, json TEXT);
        """)
        self._rows: list[tuple] = []          # (ts, o, h, l, c, v)
        self._days: list[tuple[pd.Timestamp, int]] = []   # (trade day, n bars) in order
        self._frame: pd.DataFrame | None = None

    # ------------------------------------------------------------ writes
    def extend(self, df: pd.DataFrame) -> None:
        """Bulk-load closed bars (backfill). Index ET, columns open..volume."""
        if df.empty:
            return
        df = df[COLS]
        for ts, o, h, l, c, v in zip(df.index, *(df[k].to_numpy() for k in COLS)):
            self._push(Bar(ts, float(o), float(h), float(l), float(c), int(v)), persist=False)
        with self._lock:
            self.db.executemany("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?)",
                                [(self.contract, int(r[0].timestamp()), *r[1:]) for r in self._rows[-len(df):]])
            self.db.commit()

    def append(self, bar: Bar) -> None:
        self._push(bar, persist=True)

    def _push(self, bar: Bar, persist: bool) -> None:
        if self._rows and bar.ts <= self._rows[-1][0]:
            return  # duplicates / out of order closed bars are ignored
        row = (bar.ts, bar.open, bar.high, bar.low, bar.close, int(bar.volume))
        self._rows.append(row)
        d = trade_day(bar.ts)
        if self._days and self._days[-1][0] == d:
            self._days[-1] = (d, self._days[-1][1] + 1)
        else:
            self._days.append((d, 1))
        while len(self._days) > self.history_days:
            _, n = self._days.pop(0)
            del self._rows[:n]
        self._frame = None
        if persist:
            with self._lock:
                self.db.execute("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?)",
                                (self.contract, int(bar.ts.timestamp()), *row[1:]))
                self.db.commit()

    def save_signals(self, tf: str, sigs: pd.DataFrame) -> None:
        if sigs is None or sigs.empty:
            return
        rows = [(self.contract, tf, int(pd.Timestamp(s.time).timestamp()), s.setup, s.side, s.order, s.entry,
                 s.stop, s.target, s.target_level, s.planned_r, s.risk_pts, s.regime, s.location, s.trigger)
                for s in sigs.itertuples()]
        with self._lock:
            self.db.executemany("INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.db.commit()

    def save_alert(self, al) -> None:
        with self._lock:
            self.db.execute("INSERT INTO alerts VALUES (?,?,?,?,?)",
                            (self.contract, int(al.ts.timestamp()), al.kind, al.level, al.msg))
            self.db.commit()

    def save_journal(self, trade_id: str, payload: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO journal VALUES (?,?,?)", (self.contract, trade_id, payload))
            self.db.commit()

    def load_journal(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT json FROM journal WHERE contract=?", (self.contract,))]

    # ------------------------------------------------------------ reads
    def __len__(self) -> int:
        return len(self._rows)

    @property
    def last_ts(self) -> pd.Timestamp | None:
        return self._rows[-1][0] if self._rows else None

    def frame(self) -> pd.DataFrame:
        """Ring buffer as a DataFrame (cached until the next append)."""
        if self._frame is None:
            if not self._rows:
                self._frame = pd.DataFrame(columns=COLS, index=pd.DatetimeIndex([], tz=ET, name="ts"))
            else:
                ts, *vals = zip(*self._rows)
                self._frame = pd.DataFrame(dict(zip(COLS, vals)), index=pd.DatetimeIndex(ts, name="ts"))
        return self._frame

    def load_db(self, start: pd.Timestamp | None = None) -> pd.DataFrame:
        q = "SELECT ts, open, high, low, close, volume FROM bars WHERE contract=?"
        args: list = [self.contract]
        if start is not None:
            q += " AND ts >= ?"
            args.append(int(start.timestamp()))
        with self._lock:
            df = pd.read_sql_query(q + " ORDER BY ts", self.db, params=args)
        df.index = pd.to_datetime(df.pop("ts"), unit="s", utc=True).dt.tz_convert(ET)
        return df
