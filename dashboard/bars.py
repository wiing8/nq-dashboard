"""BarBuilder: trade ticks -> closed 1m OHLCV bars.

* A minute's bar closes once the clock passes minute_end + grace (default 2 s),
  so a tick that arrives up to `grace` seconds late still lands in its bar.
* Within a bar, open/close come from the earliest/latest tick *timestamp*, not
  arrival order, so out-of-order ticks are handled.
* Ticks in the 17:00-18:00 ET maintenance hour are ignored.
* Ticks for a bar that is already closed are dropped and counted.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .feeds.base import Bar, Tick, in_maintenance

ET = "America/New_York"
MINUTE = pd.Timedelta(minutes=1)


@dataclass
class _Acc:
    first_ts: pd.Timestamp
    open: float
    high: float
    low: float
    last_ts: pd.Timestamp
    close: float
    volume: int

    def add(self, t: Tick) -> None:
        if t.ts < self.first_ts:
            self.first_ts, self.open = t.ts, t.price
        if t.ts >= self.last_ts:
            self.last_ts, self.close = t.ts, t.price
        self.high = max(self.high, t.price)
        self.low = min(self.low, t.price)
        self.volume += int(t.size)

    def bar(self, minute: pd.Timestamp) -> Bar:
        return Bar(minute, self.open, self.high, self.low, self.close, self.volume)


class BarBuilder:
    def __init__(self, grace_s: float = 2.0):
        self.grace = pd.Timedelta(seconds=grace_s)
        self._open: dict[pd.Timestamp, _Acc] = {}
        self._clock: pd.Timestamp | None = None
        self.last_closed: pd.Timestamp | None = None
        self.dropped_late = 0
        self.dropped_maintenance = 0
        self.last_price: float | None = None
        self.last_tick_ts: pd.Timestamp | None = None

    @staticmethod
    def _norm(ts) -> pd.Timestamp:
        ts = pd.Timestamp(ts)
        return ts.tz_localize(ET) if ts.tz is None else ts.tz_convert(ET)

    def seed(self, last_closed: pd.Timestamp | None) -> None:
        """Mark everything up to `last_closed` as done (after a history backfill)."""
        if last_closed is not None:
            self.last_closed = self._norm(last_closed)

    def on_tick(self, tick: Tick) -> list[Bar]:
        ts = self._norm(tick.ts)
        if ts != tick.ts:
            tick = Tick(ts, tick.price, tick.size)
        if in_maintenance(ts):
            self.dropped_maintenance += 1
            return self.on_clock(ts)
        minute = ts.floor("min")
        if self.last_closed is not None and minute <= self.last_closed:
            self.dropped_late += 1
            return self.on_clock(ts)
        acc = self._open.get(minute)
        if acc is None:
            self._open[minute] = _Acc(ts, tick.price, tick.price, tick.price, ts, tick.price, int(tick.size))
        else:
            acc.add(tick)
        if self.last_tick_ts is None or ts >= self.last_tick_ts:
            self.last_tick_ts, self.last_price = ts, tick.price
        return self.on_clock(ts)

    def on_clock(self, now) -> list[Bar]:
        now = self._norm(now)
        if self._clock is None or now > self._clock:
            self._clock = now
        out = []
        for minute in sorted(self._open):
            if minute + MINUTE + self.grace <= self._clock:
                out.append(self._open.pop(minute).bar(minute))
                self.last_closed = minute
            else:
                break
        return out

    def forming(self) -> Bar | None:
        if not self._open:
            return None
        m = max(self._open)
        return self._open[m].bar(m)

    def flush(self) -> list[Bar]:
        out = [self._open.pop(m).bar(m) for m in sorted(self._open)]
        if out:
            self.last_closed = out[-1].ts
        return out
