"""Alerts (§6.7). Each event fires once and is logged.

Events (checked on every engine State, i.e. each closed 1m bar):
  setup      ARMED (new limit-on-retest signal) / FIRED (market signal, or the armed
             limit filled within its retest window). Only from the configured
             timeframes (`alerts.setup_timeframes`, default 5m).
  sweep      a key level (PDH/PDL, Asia, London, EQH/EQL, OR5/OR15) goes from unswept to swept
  regime     5m regime change
  news       a high-impact lockout starts in <= 2 minutes
  room       room to liquidation below one planned stop (checked from the UI with live P&L)
"""
from __future__ import annotations

import io
import threading
import wave
from collections import deque
from dataclasses import dataclass

import numpy as np
import pandas as pd

KEY_SWEEP_KEYS = {"pdh", "pdl", "asia_high", "asia_low", "london_high", "london_low", "eqh", "eql",
                  "or5_high", "or5_low", "or15_high", "or15_low"}
RETEST_BARS = 3


@dataclass(frozen=True)
class Alert:
    seq: int
    ts: pd.Timestamp
    kind: str
    level: str          # info | warn | critical
    msg: str


class AlertManager:
    def __init__(self, cfg: dict, desktop: bool = False, max_log: int = 500):
        a = cfg.get("alerts", {})
        self.tfs = set(a.get("setup_timeframes", ["5m"]))
        self.log: deque[Alert] = deque(maxlen=max_log)
        self._seen: set = set()
        self._seq = 0
        self._lock = threading.Lock()
        self._prev = None
        self._armed: dict = {}            # key -> signal waiting for its retest fill
        self._room_low = False
        self.desktop = desktop
        self.store = None                 # optional BarStore for persistence

    # ---------------------------------------------------------- core
    def fire(self, key, ts: pd.Timestamp, kind: str, msg: str, level: str = "info") -> Alert | None:
        with self._lock:
            if key in self._seen:
                return None
            self._seen.add(key)
            self._seq += 1
            al = Alert(self._seq, ts, kind, level, msg)
            self.log.append(al)
        if self.store is not None:
            self.store.save_alert(al)
        if self.desktop:
            _desktop(kind, msg)
        return al

    def since(self, seq: int) -> list[Alert]:
        with self._lock:
            return [a for a in self.log if a.seq > seq]

    @property
    def last_seq(self) -> int:
        return self._seq

    # ---------------------------------------------------------- per State
    def on_state(self, st) -> list[Alert]:
        if st.ts is None:
            return []
        now = st.ts + pd.Timedelta(minutes=1)          # bar close time
        out = []

        def add(*a, **k):
            r = self.fire(*a, **k)
            if r:
                out.append(r)

        # setups
        for s in st.new_signals:
            if s["tf"] not in self.tfs:
                continue
            key = ("setup", s["tf"], str(s["time"]), s["setup"], s["side"])
            desc = (f"{s['tf']} {s['setup']} {s['side']} {s['order']} {s['entry']:,.2f} · stop {s['stop']:,.2f} · "
                    f"target {s['target']:,.2f} ({s['planned_r']}R) · {s['location']}")
            if s["order"] == "limit":
                add(key + ("ARMED",), now, "setup", "ARMED " + desc, "warn")
                self._armed[key] = s
            else:
                add(key + ("FIRED",), now, "setup", "FIRED " + desc, "critical")
        # armed limits: fill -> FIRED, else expire
        f1 = st.frame_1m
        for key, s in list(self._armed.items()):
            step = pd.Timedelta(minutes=5 if s["tf"] == "5m" else 1)
            expires = s["known_at"] + RETEST_BARS * step
            bar = f1.iloc[-1]
            long = s["side"] == "long"
            if (bar["low"] <= s["entry"]) if long else (bar["high"] >= s["entry"]):
                add(key + ("FIRED",), now, "setup", f"FIRED (limit filled) {s['tf']} {s['setup']} {s['side']} "
                    f"@ {s['entry']:,.2f}", "critical")
                del self._armed[key]
            elif now >= expires:
                del self._armed[key]

        prev = self._prev
        if prev is not None and prev.ts is not None:
            # sweeps of key levels
            was = {(l.get("key"), round(l["price"], 2)): l.get("swept") for l in prev.levels if "swept" in l}
            for l in st.levels:
                k = (l.get("key"), round(l["price"], 2))
                if l.get("key") in KEY_SWEEP_KEYS and l.get("swept") and was.get(k) is False:
                    add(("sweep",) + k + (str(l.get("born_at")),), now, "sweep",
                        f"Sweep of {l['name']} {l['price']:,.2f}", "warn")
            # 5m regime change
            if prev.regime_5m and st.regime_5m and prev.regime_5m != st.regime_5m:
                add(("regime", str(now)), now, "regime", f"5m regime {prev.regime_5m} → {st.regime_5m}")
        # news
        nw = st.news or {}
        if nw.get("alert_due") and nw.get("next") is not None:
            add(("news", str(nw["next"])), now, "news",
                f"News lockout in ≤2 min: {nw['next_name']} {nw['next']:%H:%M}", "critical")
        self._prev = st
        return out

    def check_account(self, acct: dict, now: pd.Timestamp, planned_risk_usd: float) -> Alert | None:
        """Fires when room drops below one planned stop; re-arms once room recovers."""
        low = acct["room_usd"] < planned_risk_usd
        al = None
        if low and not self._room_low:
            al = self.fire(("room", str(now)), now, "room",
                           f"Room ${acct['room_usd']:,.0f} < one planned stop (${planned_risk_usd:,.0f})", "critical")
        self._room_low = low
        return al


def _desktop(title: str, msg: str) -> None:
    try:
        from plyer import notification
        notification.notify(title=f"NQ {title}", message=msg[:250], timeout=5)
    except Exception:
        pass


def beep_wav(freq: float = 880, ms: int = 220, rate: int = 22050) -> bytes:
    t = np.arange(int(rate * ms / 1000)) / rate
    env = np.minimum(1, np.minimum(t, t[::-1]) * 40)
    y = (0.4 * env * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(y.tobytes())
    return buf.getvalue()
