"""Runner: owns the feed, BarBuilder and Engine on a background thread.
The UI only reads `snapshot()`; it never blocks the feed."""
from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass

import pandas as pd

from .bars import BarBuilder
from .config import resolve
from .engine import Engine, State
from .feeds.base import Bar, ConnStatus, Feed, Tick
from .store import BarStore


@dataclass(frozen=True)
class Live:
    """Fast-changing data, refreshed every tick (engine State changes per close)."""
    last_price: float | None
    forming: Bar | None
    now: pd.Timestamp | None
    status: ConnStatus
    mode: str
    speed: float | None
    paused: bool
    error: str | None
    bars_closed: int
    dropped_late: int


class Runner:
    def __init__(self, cfg: dict, feed: Feed, db_path: str | None = None, extras: list | None = None,
                 news_events=None):
        self.cfg = cfg
        self.feed = feed
        bcfg = cfg.get("bars", {})
        path = db_path or cfg.get("storage", {}).get("db_path", "data/nq.db")
        self.store = BarStore(path if path == ":memory:" else resolve(path),
                              contract=cfg.get("instrument", {}).get("symbol", "NQ"),
                              history_days=int(bcfg.get("history_days", 5)))
        self.builder = BarBuilder(grace_s=float(bcfg.get("close_grace_s", 2.0)))
        if news_events is None:
            from .news import load_calendar
            npath = resolve(cfg.get("news", {}).get("path", "data/us_calendar.csv"))
            news_events = load_calendar(npath) if npath.exists() else None
        self.news_df = news_events
        self.engine = Engine(cfg, self.store, news_events=news_events, extras=extras)
        self.error: str | None = None
        self.bars_closed = 0
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.listeners: list = []          # callables(State) after each close (alerts, journal)

    # ------------------------------------------------------------ lifecycle
    def start(self) -> "Runner":
        if self._thread and self._thread.is_alive():
            return self
        self._thread = threading.Thread(target=self._run, name="feed-runner", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.feed.stop()

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        try:
            hist = self.feed.backfill(int(self.cfg.get("bars", {}).get("history_days", 5)))
            if hist is not None and not hist.empty:
                self.engine.backfill(hist)
                self.builder.seed(hist.index[-1])
                self.builder.last_price = float(hist["close"].iloc[-1])
            self.feed.run(self._on_tick, self._on_clock)
            for bar in self.builder.flush():
                self._on_bar(bar)
        except Exception:  # surface in the UI instead of dying silently
            self.error = traceback.format_exc()
            self.feed.status = ConnStatus("red", "runner error (see log)")

    # ------------------------------------------------------------ callbacks
    def _on_tick(self, tick: Tick) -> None:
        with self._lock:
            closed = self.builder.on_tick(tick)
        for b in closed:
            self._on_bar(b)

    def _on_clock(self, now: pd.Timestamp) -> None:
        with self._lock:
            closed = self.builder.on_clock(now)
        for b in closed:
            self._on_bar(b)

    def _on_bar(self, bar: Bar) -> None:
        st = self.engine.on_bar(bar)
        self.bars_closed += 1
        for fn in self.listeners:
            try:
                fn(st)
            except Exception:
                self.error = traceback.format_exc()

    # ------------------------------------------------------------ reads
    @property
    def state(self) -> State:
        return self.engine.state

    def snapshot(self) -> tuple[State, Live]:
        st = self.engine.state
        with self._lock:
            forming = self.builder.forming()
            last = self.builder.last_price
        live = Live(
            last_price=last if last is not None else st.last_price,
            forming=forming,
            now=self.feed.now(),
            status=self.feed.status,
            mode=self.feed.mode,
            speed=getattr(self.feed, "speed", None),
            paused=getattr(self.feed, "paused", False),
            error=self.error,
            bars_closed=self.bars_closed,
            dropped_late=self.builder.dropped_late,
        )
        return st, live

    def wait_for_state(self, timeout: float = 30.0) -> State:
        t0 = time.time()
        while self.engine.state.ts is None and time.time() - t0 < timeout and not self.error:
            time.sleep(0.05)
        return self.engine.state
