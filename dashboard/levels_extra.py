"""Extra levels (§6.3): NY midnight open, 09:30 open, 09:00-10:00 range,
session/RTH VWAP ±1/2σ, equal highs/lows, opening ranges. Also tags every level
with born_at / swept / swept_at. Only closed bars are used."""
from __future__ import annotations

import numpy as np
import pandas as pd

ET = "America/New_York"
TICK = 0.25


def _day_start(ts: pd.Timestamp) -> pd.Timestamp:
    d = (ts + pd.Timedelta(hours=6)).normalize()
    return d - pd.Timedelta(hours=6)


def _at(day: pd.Timestamp, hm: str) -> pd.Timestamp:
    """Wall-clock hh:mm on the calendar date the trading day ends."""
    h, m = map(int, hm.split(":"))
    d = (day + pd.Timedelta(hours=6)).normalize()
    return d + pd.Timedelta(hours=h, minutes=m)


def vwap(df: pd.DataFrame) -> pd.DataFrame:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    v = df["volume"].astype(float).clip(lower=0)
    v = v.where(v > 0, 1.0) if v.sum() == 0 else v
    cv = v.cumsum()
    vw = (tp * v).cumsum() / cv
    var = ((tp ** 2) * v).cumsum() / cv - vw ** 2
    sd = np.sqrt(var.clip(lower=0))
    return pd.DataFrame({"vwap": vw, "up1": vw + sd, "dn1": vw - sd, "up2": vw + 2 * sd, "dn2": vw - 2 * sd})


def _swings(df: pd.DataFrame, k: int = 2):
    """Confirmed fractal swings: list of (price, bar_pos, confirmed_at), vectorised."""
    h, l = df["high"], df["low"]
    win = 2 * k + 1
    sh = (h == h.rolling(win, center=True, min_periods=win).max()).to_numpy()
    sl = (l == l.rolling(win, center=True, min_periods=win).min()).to_numpy()
    idx, hv, lv = df.index, h.to_numpy(), l.to_numpy()
    highs = [(hv[j], j, idx[j + k]) for j in np.flatnonzero(sh)]
    lows = [(lv[j], j, idx[j + k]) for j in np.flatnonzero(sl)]
    return highs, lows


def equal_levels(points, tol: float, side: str, df: pd.DataFrame, max_gap: int = 120) -> list[dict]:
    """Pairs of swing points within tol, at most `max_gap` bars apart, with no
    trade beyond the pair's extreme in between (true resting liquidity)."""
    out, used = [], set()
    hv, lv = df["high"].to_numpy(), df["low"].to_numpy()
    for a in range(len(points)):
        pa, ja, ca = points[a]
        for b in range(a + 1, len(points)):
            pb, jb, cb = points[b]
            if jb - ja > max_gap:
                break
            if abs(pa - pb) > tol or a in used or b in used:
                continue
            ext = max(pa, pb) if side == "high" else min(pa, pb)
            seg = hv[ja + 1:jb] if side == "high" else lv[ja + 1:jb]
            if len(seg) and ((seg.max() > ext) if side == "high" else (seg.min() < ext)):
                continue
            used.update((a, b))
            out.append(dict(name="EQH" if side == "high" else "EQL", key=f"eq{side[0]}", kind="liquidity",
                            price=float(ext), side=side, tf="1m", born_at=cb))
    return out


def mark_swept(levels: list[dict], df: pd.DataFrame) -> list[dict]:
    """swept = a closed bar after born_at traded through the level."""
    idx = df.index
    hv, lv_ = df["high"].to_numpy(), df["low"].to_numpy()
    # suffix extremes: max high / min low from position i to the end
    sh = np.maximum.accumulate(hv[::-1])[::-1]
    sl = np.minimum.accumulate(lv_[::-1])[::-1]
    out = []
    for lv in levels:
        lv = dict(lv)
        if lv.get("kind") in ("fvg", "vwap", "band"):
            out.append(lv)
            continue
        born = lv.get("born_at")
        i = len(idx) if born is None else int(idx.searchsorted(born, side="right"))
        p = lv["price"]
        hit = i < len(idx) and (sh[i] > p if lv["side"] == "high" else sl[i] < p)
        lv["swept"] = bool(hit)
        if hit:
            seg = hv[i:] > p if lv["side"] == "high" else lv_[i:] < p
            lv["swept_at"] = idx[i + int(np.argmax(seg))]
        else:
            lv["swept_at"] = None
        out.append(lv)
    return out


BORN = {"pdh": None, "pdl": None, "asia_high": "00:00", "asia_low": "00:00",
        "london_high": "05:00", "london_low": "05:00"}


def compute(df: pd.DataFrame, base_levels, atr14: float | None) -> tuple[list[dict], pd.DataFrame | None]:
    """df: ring buffer of closed 1m bars. Returns (all levels with swept flags, VWAP frame for today)."""
    ts = df.index[-1]
    day0 = _day_start(ts)
    today = df[df.index >= day0]
    lv: list[dict] = []
    for b in base_levels:
        b = dict(b)
        if b.get("born_at") is None:
            if b["kind"] == "session":
                hm = BORN.get(b["key"])
                b["born_at"] = day0 if hm is None else _at(day0, hm) - pd.Timedelta(minutes=1)
        lv.append(b)

    def first(t0):
        x = today[today.index >= t0]
        return x.iloc[0] if len(x) else None

    mid = _at(day0, "00:00")
    if (r := first(mid)) is not None and ts >= mid:
        lv.append(dict(name="NY midnight open", key="ny_mid", kind="open", price=float(r["open"]),
                       side="high" if r["open"] > today["close"].iloc[-1] else "low", tf="1m", born_at=mid))
    rth = _at(day0, "09:30")
    if ts >= rth and (r := first(rth)) is not None:
        lv.append(dict(name="09:30 open", key="rth_open", kind="open", price=float(r["open"]),
                       side="high" if r["open"] > today["close"].iloc[-1] else "low", tf="1m", born_at=rth))
    # 09:00-10:00 hourly range (Silver Bullet reference): known once 10:00 closes
    h0, h1 = _at(day0, "09:00"), _at(day0, "10:00")
    hr = today[(today.index >= h0) & (today.index < h1)]
    if ts >= h1 - pd.Timedelta(minutes=1) and len(hr):
        lv += [dict(name="09-10 high", key="h9_high", kind="range", price=float(hr["high"].max()), side="high",
                    tf="1m", born_at=hr.index[-1]),
               dict(name="09-10 low", key="h9_low", kind="range", price=float(hr["low"].min()), side="low",
                    tf="1m", born_at=hr.index[-1])]
    # opening ranges
    for mins in (5, 15):
        orng = today[(today.index >= rth) & (today.index < rth + pd.Timedelta(minutes=mins))]
        if ts >= rth + pd.Timedelta(minutes=mins - 1) and len(orng):
            lv += [dict(name=f"OR{mins} high", key=f"or{mins}_high", kind="range", price=float(orng["high"].max()),
                        side="high", tf="1m", born_at=orng.index[-1]),
                   dict(name=f"OR{mins} low", key=f"or{mins}_low", kind="range", price=float(orng["low"].min()),
                        side="low", tf="1m", born_at=orng.index[-1])]
    # equal highs / lows from today's confirmed 1m swings
    tol = max(2 * TICK, 0.15 * (atr14 or 0))
    highs, lows = _swings(today)
    lv += equal_levels(highs, tol, "high", today) + equal_levels(lows, tol, "low", today)

    # swing born_at: the last confirmed swing with that price
    for b in lv:
        if b.get("kind") == "swing" and b.get("born_at") is None:
            pts = highs if b["side"] == "high" else lows
            match = [c for p, _, c in pts if abs(p - b["price"]) < 1e-9]
            b["born_at"] = match[-1] if match else day0

    # VWAPs
    sv = vwap(today) if len(today) else None
    vw = None
    if sv is not None:
        vw = sv.add_prefix("s_")
        rt = today[today.index >= rth]
        if len(rt):
            vw = vw.join(vwap(rt).add_prefix("r_"))
        last = vw.iloc[-1]
        for pre, nm in (("s_", "Session VWAP"), ("r_", "RTH VWAP")):
            if f"{pre}vwap" in vw and pd.notna(last.get(f"{pre}vwap")):
                lv.append(dict(name=nm, key=f"{pre}vwap", kind="vwap", price=float(last[f"{pre}vwap"]),
                               side="na", tf="1m",
                               sd1=float(last[f"{pre}up1"] - last[f"{pre}vwap"])))
    lv = mark_swept(lv, today if len(today) else df)
    keep_after = ts - pd.Timedelta(minutes=30)
    lv = [x for x in lv if x.get("kind") != "liquidity" or not x["swept"] or x["swept_at"] >= keep_after]
    return lv, vw


def extra(engine, state) -> dict:
    atr = state.noise.get("atr14_1m") if state.noise else None
    levels, vw = compute(engine.store.frame(), state.levels, atr)
    return {"levels": tuple(levels), "vwap": vw}
