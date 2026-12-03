"""Status card (§6.9), extending pattern_engine.status.report.

Format:
  Status / Regime / Bias / Above / Below / Waiting for / Invalidation /
  Noise / Account / Next

It reports state only; it never calls direction.
"""
from __future__ import annotations

import pandas as pd

from pattern_engine import regime as rg
from pattern_engine.status import htf_bias
from pattern_engine.levels import trade_date

LABELS = {
    "pdh": "PDH", "pdl": "PDL", "asia_high": "Asia high", "asia_low": "Asia low",
    "london_high": "London high", "london_low": "London low",
    "swing_high": "swing high", "swing_low": "swing low",
}
RETEST_BARS = 3


def fmt(p: float | None) -> str:
    if p is None or pd.isna(p):
        return "—"
    s = f"{p:,.2f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def base_levels(a1: pd.DataFrame, a5: pd.DataFrame | None) -> list[dict]:
    """Levels known as of the last closed bar, from pattern_engine columns."""
    out: list[dict] = []
    r1 = a1.iloc[-1]
    for col in ("pdh", "pdl", "asia_high", "asia_low", "london_high", "london_low"):
        v = r1.get(col)
        if pd.notna(v):
            out.append(dict(name=LABELS[col], key=col, kind="session", price=float(v), tf="1m",
                            side="high" if col.endswith(("h", "high")) else "low"))
    frames = [("1m", a1)] + ([("5m", a5)] if a5 is not None and len(a5) else [])
    for tf, f in frames:
        r = f.iloc[-1]
        for col in ("swing_high", "swing_low"):
            v = r.get(col)
            if pd.notna(v):
                out.append(dict(name=f"{tf} {LABELS[col]}", key=col, kind="swing", price=float(v), tf=tf,
                                side="high" if col == "swing_high" else "low"))
        for kind, bot, top in (("bull_fvg", "bull_fvg_bot", "bull_fvg_top"), ("bear_fvg", "bear_fvg_bot", "bear_fvg_top")):
            if pd.notna(r.get(bot)):
                born = _run_start(f, bot)
                out.append(dict(name=f"{tf} FVG", key=kind, kind="fvg", lo=float(r[bot]), hi=float(r[top]),
                                price=(float(r[bot]) + float(r[top])) / 2, tf=tf, born_at=born,
                                side="low" if kind == "bull_fvg" else "high"))
    return out


def _run_start(f: pd.DataFrame, col: str) -> pd.Timestamp:
    """First bar of the trailing run where `col` holds its current value."""
    s = f[col]
    v = s.iloc[-1]
    same = (s == v).to_numpy()
    i = len(same) - 1
    while i > 0 and same[i - 1]:
        i -= 1
    return f.index[i]


def _level_text(lv: dict) -> str:
    if lv["kind"] == "fvg":
        txt = f"{lv['name']} {fmt(lv['lo'])}–{fmt(lv['hi'])}"
    else:
        txt = f"{lv['name']} {fmt(lv['price'])}"
    if lv["kind"] == "fvg" and lv.get("_inside"):
        txt += " (inside)"
    if "swept" in lv:
        txt += " (swept)" if lv["swept"] else " (unswept)"
    return txt


def nearest(levels, price: float, above: bool, n: int = 2) -> list[dict]:
    def dist(lv):
        if lv["kind"] == "fvg":
            if lv["lo"] <= price <= lv["hi"]:
                # price inside a zone: bearish FVG = resistance (above), bullish = support (below)
                return 0.0 if (lv["side"] == "high") == above else -1.0
            edge = lv["lo"] if above else lv["hi"]
            return (edge - price) if above else (price - edge)
        return (lv["price"] - price) if above else (price - lv["price"])
    cands = [(dist(lv), lv) for lv in levels if lv.get("kind") not in ("band", "vwap")]
    cands = [(d, lv) for d, lv in cands if d >= 0 and not (lv.get("swept") and lv.get("kind") != "fvg")]
    cands.sort(key=lambda x: x[0])
    seen, out = set(), []
    for _, lv in cands:
        key = round(lv["price"], 2)
        if key in seen:
            continue
        seen.add(key)
        if lv["kind"] == "fvg" and lv["lo"] <= price <= lv["hi"]:
            lv = {**lv, "_inside": True}
        out.append(lv)
        if len(out) == n:
            break
    return out


def _setup_status(st, a1: pd.DataFrame) -> tuple[str, str, str, str]:
    """(status, waiting_for, invalidation, next)."""
    reg = st.regime_5m or st.regime_1m
    if reg in (rg.CHOP, rg.NEWS_LOCK):
        why = "news lockout" if reg == rg.NEWS_LOCK else "CHOP"
        return "NONE", f"regime to change (no trades in {why})", "—", "NO TRADE"
    sigs = list(st.signals)
    if sigs:
        last = sigs[-1]
        plan = (f"{last['tf']} {last['setup']} {last['side']} {last['order']} {fmt(last['entry'])}, "
                f"stop {fmt(last['stop'])}, target {fmt(last['target'])} ({last['planned_r']}R)")
        inval = f"price through {fmt(last['stop'])}"
        if last["known_at"] == st.ts + pd.Timedelta(minutes=1):
            return f"FIRED {last['tf']} {last['setup']} {last['side']}", plan, inval, "CHECK PLANNER, then act or pass"
        if last["order"] == "limit":
            step = pd.Timedelta(minutes=5 if last["tf"] == "5m" else 1)
            expires = last["known_at"] + RETEST_BARS * step
            after = a1[a1.index >= last["known_at"]]
            long = last["side"] == "long"
            if st.ts + pd.Timedelta(minutes=1) <= expires:
                filled = (after["low"] <= last["entry"]).any() if long else (after["high"] >= last["entry"]).any()
                stopped = (after["low"] <= last["stop"]).any() if long else (after["high"] >= last["stop"]).any()
                if stopped:
                    return f"INVALID {last['tf']} {last['setup']} {last['side']}", "stop traded before/at fill", inval, "WAIT"
                if not filled:
                    left = int((expires - st.ts - pd.Timedelta(minutes=1)) / step)
                    return (f"ARMED {last['tf']} {last['setup']} {last['side']}",
                            f"retest fill at {fmt(last['entry'])} (expires in {left} {last['tf']} bars)", inval, "WAIT for fill")
    allowed = st.allowed_setups
    if not allowed:
        return "NONE", "an allowed regime", "—", "WAIT"
    price = st.last_price
    atr5 = st.frame_5m["atr"].iloc[-1] if st.frame_5m is not None and len(st.frame_5m) else a1["atr"].iloc[-1]
    near = 0.5 * float(atr5) if pd.notna(atr5) else 0
    up = nearest(st.levels, price, True, 1)
    dn = nearest(st.levels, price, False, 1)
    cand = [lv for lv in up + dn if abs(lv["price"] - price) <= near]
    if cand:
        lv = min(cand, key=lambda x: abs(x["price"] - price))
        edge = lv.get("hi", lv["price"]) if lv["price"] > price else lv.get("lo", lv["price"])
        if lv["kind"] == "fvg":
            wait = f"reaction in {_level_text(lv)} + trigger candle ({', '.join(allowed)})"
        else:
            wait = f"sweep of {fmt(lv['price'])} + 1m close back inside + MSS"
        side = "above" if lv["price"] > price else "below"
        inval = f"5m close {'>' if side == 'above' else '<'} {fmt(edge + (2 if side == 'above' else -2))}"
        return "WATCHING", wait, inval, "WAIT"
    return "NONE", f"price at a level; setups allowed: {', '.join(allowed)}", "—", "WAIT"


def build_card(st, cfg: dict) -> tuple[dict, dict]:
    a1 = st.frame_1m
    a5 = st.frame_5m
    price = st.last_price
    status, waiting, inval, nxt = _setup_status(st, a1)

    reg5 = st.regime_5m or "—"
    reg1 = st.regime_1m or "—"
    why5 = st.regime_5m_why.replace("5m ", "5m ", 1)
    regime_line = f"{reg5} ({why5})   | 1m: {reg1}"

    bias_frame = a5 if a5 is not None and len(a5) else a1
    td = trade_date(a1.index)
    today = a1[td == td.iloc[-1]]
    lo, hi = today["low"].min(), today["high"].max()
    zone = "premium" if price > (hi + lo) / 2 else "discount"
    bias = f"{htf_bias(bias_frame)} 1H; price in {zone} of today's range"

    above = " · ".join(_level_text(l) for l in nearest(st.levels, price, True)) or "none"
    below = " · ".join(_level_text(l) for l in nearest(st.levels, price, False)) or "none"

    n = st.noise
    noise = (f"stop floor {n['stop_floor']:.1f} pts · 1m bars {n['tod_ratio']:.1f}× normal for this window"
             if n and n.get("stop_floor") is not None and n.get("tod_ratio") is not None
             else (f"stop floor {n['stop_floor']:.1f} pts" if n and n.get("stop_floor") is not None else "—"))
    c = st.challenge
    account = (f"room ${c['room_usd']:,.0f} ({c['room_pts']:.1f} pts at {c['contracts']} {c['instrument']}) · "
               f"pass odds {c['pass_odds']:.0%}" if c else "—")
    if c and c.get("day_over"):
        nxt = "DAY OVER"

    card = {
        "Status": status, "Regime": regime_line, "Bias": bias, "Above": above, "Below": below,
        "Waiting for": waiting, "Invalidation": inval, "Noise": noise, "Account": account, "Next": nxt,
    }
    help_ = {
        "Status": "NONE / WATCHING (price within 0.5×5m ATR of a level, setups allowed) / ARMED (limit setup "
                  "waiting for its retest, 3 bars) / FIRED (setup triggered on this close) / INVALID (stop traded first).",
        "Regime": "pattern_engine.regime.classify on closed 5m bars (primary) and 1m bars: ADX(14) vs 25/20, "
                  "Keltner (20 EMA ± 2 ATR) breakouts in the last 10 bars, EMA21 crosses in 12 bars.",
        "Bias": "1H closes vs 1H EMA21 plus higher-highs/higher-lows over the last 6 1H bars; premium/discount = "
                "price vs midpoint of today's (18:00→) range.",
        "Above": "Nearest two levels above price: PDH, Asia/London highs, confirmed swing highs, unfilled FVGs, "
                 "and (phase 2) NY opens, opening range, equal highs.",
        "Below": "Nearest two levels below price, same sources as Above.",
        "Waiting for": "What has to happen next for an allowed setup at the nearest level.",
        "Invalidation": "Price action that cancels the idea.",
        "Noise": "stop floor = 1.5 × mean 1m range of the last 20 bars; ratio = that mean ÷ the 5-year baseline "
                 "for this 30-min window (scaled to price).",
        "Account": "Room = max loss + day P&L; pts = room ÷ ($/pt × contracts). Pass odds from the no-edge DP.",
        "Next": "WAIT unless a setup fired; never a direction call.",
    }
    return card, help_
