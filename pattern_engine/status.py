"""Live status card in the same format as the playbook's screenshot protocol:
Regime / Bias / Nearest locations / Setup status / Waiting for / Invalidation.
It reports state, never a directional call.
"""
from __future__ import annotations

import pandas as pd

from . import regime as rg
from .levels import trade_date

ABOVE = ["pdh", "asia_high", "london_high", "swing_high", "bear_fvg_bot", "kc_upper"]
BELOW = ["pdl", "asia_low", "london_low", "swing_low", "bull_fvg_top", "kc_lower"]


def htf_bias(frame: pd.DataFrame, rule: str = "60min") -> str:
    """1H bias from closes vs the 1H 21 EMA and the last two 1H swings."""
    hb = frame[["open", "high", "low", "close"]].resample(rule).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    if len(hb) < 25:
        return "unclear (not enough 1H bars)"
    e = hb["close"].ewm(span=21, adjust=False).mean()
    last3 = (hb["close"].iloc[-3:] > e.iloc[-3:])
    hh = hb["high"].iloc[-6:-3].max() < hb["high"].iloc[-3:].max()
    hl = hb["low"].iloc[-6:-3].min() < hb["low"].iloc[-3:].min()
    if last3.all() and hh and hl:
        return "bullish"
    if (~last3).all() and not hh and not hl:
        return "bearish"
    return "unclear"


def report(frame: pd.DataFrame, signals: pd.DataFrame | None = None) -> dict:
    r = frame.iloc[-1]
    ts = frame.index[-1]
    reg = r["regime"]
    close = float(r["close"])

    td = trade_date(frame.index)
    today = frame[td == td.iloc[-1]]
    lo, hi = today["low"].min(), today["high"].max()
    zone = "premium" if close > (hi + lo) / 2 else "discount"

    def nearest(cols, above):
        best = None
        for c in cols:
            v = r.get(c)
            if pd.isna(v):
                continue
            if (above and v > close) or (not above and v < close):
                if best is None or abs(v - close) < abs(best[0] - close):
                    best = (float(v), c)
        return f"{best[1]} {best[0]:.2f}" if best else "none"

    why = f"ADX {r['adx']:.1f}{' rising' if r['adx_rising'] else ''}, EMA crosses(12) {int(r['ema_crosses_12'])}"
    allowed = sorted(rg.ALLOWED_SETUPS.get(reg, set()))

    status, waiting, next_ = "NONE", "", "WAIT"
    if reg in (rg.CHOP, rg.NEWS_LOCK):
        status, waiting = "NONE", "regime to change (no trades in CHOP / NEWS_LOCK)"
    elif signals is not None and not signals.empty:
        last = signals.iloc[-1]
        age = (frame.index.get_loc(ts) - frame.index.get_loc(last["time"]))
        if age == 0:
            status = f"FIRED {last['setup']} {last['side']}"
            waiting = f"{last['order']} entry {last['entry']:.2f}, stop {last['stop']:.2f}, target {last['target']:.2f} ({last['planned_r']}R)"
            next_ = "EXECUTE per plan or pass"
        elif age <= 3 and last["order"] == "limit":
            status = f"ARMED {last['setup']} {last['side']}"
            waiting = f"retest fill at {last['entry']:.2f} (expires in {3 - age} bars)"
    if status == "NONE" and allowed:
        waiting = f"a trigger at a level for setups {', '.join(allowed)}"

    return {
        "time": ts.strftime("%Y-%m-%d %H:%M ET"),
        "regime": f"{reg} ({why})",
        "allowed_setups": ", ".join(allowed) or "none",
        "bias": f"{htf_bias(frame)} 1H; price in {zone} of today's range",
        "nearest_above": nearest(ABOVE, True),
        "nearest_below": nearest(BELOW, False),
        "setup_status": status,
        "waiting_for": waiting,
        "next": next_,
    }
