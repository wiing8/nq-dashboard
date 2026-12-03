"""Feed interface. A feed delivers (a) a history backfill of closed 1m bars and
(b) a stream of trade ticks plus clock pulses. It never sends orders.
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd


@dataclass(frozen=True)
class Tick:
    ts: pd.Timestamp          # tz-aware, ET
    price: float
    size: int = 0


@dataclass(frozen=True)
class Bar:
    ts: pd.Timestamp          # minute START, tz-aware ET
    open: float
    high: float
    low: float
    close: float
    volume: int = 0

    def as_dict(self) -> dict:
        return {"ts": self.ts, "open": self.open, "high": self.high, "low": self.low,
                "close": self.close, "volume": self.volume}


@dataclass
class ConnStatus:
    level: str = "red"        # green | amber | red
    message: str = "not connected"
    since: pd.Timestamp | None = None
    extra: dict = field(default_factory=dict)


OnTick = Callable[[Tick], None]
OnClock = Callable[[pd.Timestamp], None]


class Feed(ABC):
    mode: str = "base"

    def __init__(self) -> None:
        self.status = ConnStatus()
        self._stop = threading.Event()

    @abstractmethod
    def backfill(self, days: int) -> pd.DataFrame:
        """Closed 1m bars (index ET, columns open/high/low/close/volume) for the
        `days` trading days before the stream starts."""

    @abstractmethod
    def run(self, on_tick: OnTick, on_clock: OnClock) -> None:
        """Blocking: stream ticks and clock pulses until stop() or end of data."""

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def now(self) -> pd.Timestamp:
        return pd.Timestamp.now(tz="America/New_York")


def in_maintenance(ts: pd.Timestamp) -> bool:
    """17:00-18:00 ET daily maintenance hour."""
    return ts.hour == 17
