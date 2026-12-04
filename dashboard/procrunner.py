"""Run feed + BarBuilder + Engine + alerts in a child process so Streamlit's
rendering never competes with the engine for the GIL.

Child -> UI (out queue): ("state", State) once per closed bar, trimmed to what the
UI draws; ("live", Live, account) every 250 ms; ("alerts", [Alert]) as they fire.
UI -> child (cmd queue): speed, pause, stop, account check (room alert).

`ProcRunner` mirrors the in-process Runner API the app uses: snapshot(), state,
feed.speed/paused/account_snapshot(), alerts.log/since/last_seq/check_account, stop().
"""
from __future__ import annotations

import multiprocessing as mp
import queue
import threading
import time
from collections import deque
from dataclasses import replace

import pandas as pd

from .engine import State
from .feeds.base import ConnStatus

UI_BARS_1M = 1500
UI_BARS_5M = 600
LIVE_PERIOD_S = 0.25


def trim(st: State) -> State:
    return replace(st,
                   frame_1m=None if st.frame_1m is None else st.frame_1m.iloc[-UI_BARS_1M:],
                   frame_5m=None if st.frame_5m is None else st.frame_5m.iloc[-UI_BARS_5M:])


def make_feed(cfg: dict, spec: dict):
    from .config import resolve
    if spec["mode"] == "replay":
        from .feeds import ReplayFeed
        return ReplayFeed(resolve(spec["path"]), spec["date"], speed=spec["speed"], start=spec.get("start"),
                          grace_s=float(cfg.get("bars", {}).get("close_grace_s", 2.0)),
                          realtime=spec.get("realtime", True))
    from .feeds.projectx_feed import ProjectXFeed
    return ProjectXFeed(cfg)


def child_main(cfg: dict, spec: dict, out_q, cmd_q) -> None:
    from .alerts import AlertManager
    from .runner import Runner

    feed = make_feed(cfg, spec)
    runner = Runner(cfg, feed, db_path=":memory:" if spec["mode"] == "replay" else None)
    alerts = AlertManager(cfg, desktop=bool(cfg.get("alerts", {}).get("desktop")))
    alerts.store = runner.store
    runner.listeners.append(alerts.on_state)
    runner.listeners.append(lambda st: out_q.put(("state", trim(st))))
    runner.start()
    sent_seq = 0
    published_backfill = False
    while True:
        try:
            while True:
                cmd, *args = cmd_q.get_nowait()
                if cmd == "stop":
                    feed.stop()
                    return
                if cmd == "speed" and hasattr(feed, "speed"):
                    feed.speed = float(args[0])
                elif cmd == "paused" and hasattr(feed, "paused"):
                    feed.paused = bool(args[0])
                elif cmd == "account":
                    alerts.check_account(*args)
        except queue.Empty:
            pass
        st, live = runner.snapshot()
        if not published_backfill and st.ts is not None:
            out_q.put(("state", trim(st)))          # the backfill State (no bar closed yet)
            published_backfill = True
        acct = feed.account_snapshot() if hasattr(feed, "account_snapshot") else None
        out_q.put(("live", live, acct))
        new = alerts.since(sent_seq)
        if new:
            sent_seq = new[-1].seq
            out_q.put(("alerts", new))
        if not runner.alive and live.error:
            time.sleep(1.0)
        time.sleep(LIVE_PERIOD_S)


# ---------------------------------------------------------------- UI-side proxies
class _FeedProxy:
    def __init__(self, owner: "ProcRunner", mode: str, speed: float | None):
        self._o, self.mode = owner, mode
        self._speed, self._paused = speed, False
        self._account = None

    @property
    def speed(self):
        return self._speed

    @speed.setter
    def speed(self, v):
        if v != self._speed:
            self._speed = v
            self._o._send("speed", v)

    @property
    def paused(self):
        return self._paused

    @paused.setter
    def paused(self, v):
        self._paused = bool(v)
        self._o._send("paused", bool(v))

    def account_snapshot(self) -> dict:
        return self._account or {"pnl": 0.0, "realized": 0.0, "unrealized": 0.0, "losses": 0, "position": None,
                                 "balance": None, "fills": []}

    def stop(self):
        self._o.stop()


class _AlertsProxy:
    def __init__(self, owner: "ProcRunner"):
        self._o = owner
        self.log: deque = deque(maxlen=500)
        self.last_seq = 0
        self._lock = threading.Lock()

    def _add(self, alerts):
        with self._lock:
            self.log.extend(alerts)
            self.last_seq = alerts[-1].seq

    def since(self, seq: int):
        with self._lock:
            return [a for a in self.log if a.seq > seq]

    def check_account(self, acct: dict, now: pd.Timestamp, planned_risk_usd: float):
        self._o._send("account", {"room_usd": acct["room_usd"]}, now, planned_risk_usd)


class ProcRunner:
    def __init__(self, cfg: dict, spec: dict, news_df=None):
        self.cfg, self.spec = cfg, spec
        ctx = mp.get_context("spawn")
        self._out, self._cmd = ctx.Queue(), ctx.Queue()
        self._proc = ctx.Process(target=child_main, args=(cfg, spec, self._out, self._cmd), daemon=True,
                                 name="nq-engine")
        self.feed = _FeedProxy(self, spec["mode"], spec.get("speed"))
        self.alerts = _AlertsProxy(self)
        self.news_df = news_df
        self._state = State()
        self._live = None
        self._stopped = False
        self._rx = threading.Thread(target=self._receive, daemon=True, name="engine-rx")

    def start(self) -> "ProcRunner":
        # spawn re-imports __main__ in the child; under Streamlit that is app.py, which would
        # start another engine. Hide it for the duration of start().
        import sys
        import types
        main = sys.modules.get("__main__")
        sys.modules["__main__"] = types.ModuleType("__main__")
        try:
            self._proc.start()
        finally:
            sys.modules["__main__"] = main
        self._rx.start()
        return self

    def _send(self, *msg):
        if not self._stopped:
            self._cmd.put(msg)

    def _receive(self):
        while not self._stopped:
            try:
                msg = self._out.get(timeout=1.0)
            except queue.Empty:
                if not self._proc.is_alive():
                    self._live = None if self._live is None else replace(
                        self._live, status=ConnStatus("red", "engine process exited"),
                        error=self._live.error or f"engine process exited (code {self._proc.exitcode})")
                continue
            except (EOFError, OSError):
                return
            kind = msg[0]
            if kind == "state":
                self._state = msg[1]
            elif kind == "live":
                self._live, self.feed._account = msg[1], msg[2]
                self.feed._paused = msg[1].paused
            elif kind == "alerts":
                self.alerts._add(msg[1])

    @property
    def state(self) -> State:
        return self._state

    @property
    def alive(self) -> bool:
        return self._proc.is_alive()

    def snapshot(self):
        live = self._live
        if live is None:
            from .runner import Live
            live = Live(None, None, None, ConnStatus("amber", "starting engine process…"), self.spec["mode"],
                        self.spec.get("speed"), False, None, 0, 0)
        return self._state, live

    def stop(self):
        self._send("stop")
        self._stopped = True
        self._proc.join(timeout=3)
        if self._proc.is_alive():
            self._proc.terminate()
