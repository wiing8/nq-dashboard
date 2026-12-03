"""Setup scanner for playbook setups A-D.

`analyze(df)` runs the whole stack (indicators -> levels -> regime -> candle
patterns) and `scan(frame)` returns one row per setup that fired, with entry,
stop, target and planned R. Signals are evaluated on CLOSED bars only.

Setup recap (see the NQ Funded Playbook):
  A  trend continuation pullback into 21 EMA / Keltner mid / FVG + trigger
  B  liquidity sweep (PDH/PDL, Asia, London, swing) + close back inside + trigger
  C  range fade at a Keltner band + rejection trigger, target = midline
  D  compression (NR4/NR7/inside bar, ATR below avg) + close outside + ADX up,
     entry = limit on the retest of the broken edge
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np
import pandas as pd

from . import candles, indicators, levels, regime as rg

TICK = 0.25


@dataclass
class ScanConfig:
    min_r: float = 2.0
    stop_buffer_ticks: int = 2
    min_risk_atr: float = 0.5       # stops closer than this get widened (then R re-checked)
    near_atr: float = 0.25          # "touching" a location = within this many ATRs
    sweep_lookback: int = 3         # trigger must come within N bars of the sweep
    compression_lookback: int = 5
    retest_bars: int = 3            # D: limit order lives this many bars
    rth_only: bool = False          # restrict entries to 09:30-15:30 ET
    no_lunch: bool = True           # skip 11:30-13:30 ET


def analyze(df: pd.DataFrame, news_events: Iterable[pd.Timestamp] | None = None,
            regime_kw: dict | None = None) -> pd.DataFrame:
    """Normalise columns, then add indicators, levels, regime and patterns.
    `regime_kw` (e.g. adx_trend / adx_range) is passed to regime.classify()."""
    d = df.rename(columns=str.lower)
    missing = {"open", "high", "low", "close"} - set(d.columns)
    if missing:
        raise ValueError(f"missing OHLC columns: {missing}")
    d = levels.to_et(d).sort_index()
    d = indicators.add_indicators(d)
    d = levels.add_levels(d)
    d = d.join(rg.classify(d, news_events, **(regime_kw or {})))
    pats = candles.detect(d)
    d = d.join(pats.add_prefix("pat_"))
    d = d.join(candles.triggers(pats))
    return d


def _nearest_above(row: pd.Series, price: float, cols: list[str]) -> tuple[float, str] | None:
    best = None
    for c in cols:
        v = row.get(c)
        if pd.notna(v) and v > price and (best is None or v < best[0]):
            best = (float(v), c)
    return best


def _nearest_below(row: pd.Series, price: float, cols: list[str]) -> tuple[float, str] | None:
    best = None
    for c in cols:
        v = row.get(c)
        if pd.notna(v) and v < price and (best is None or v > best[0]):
            best = (float(v), c)
    return best


def _target_for(row: pd.Series, side: int, entry: float, stop: float, min_r: float,
                cols: list[str]) -> tuple[float, str] | None:
    """Nearest liquidity level in the trade direction that still pays min_r.
    Levels closer than min_r are skipped (you'd be aiming short of 2R)."""
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    cands = []
    for c in cols:
        v = row.get(c)
        if pd.isna(v):
            continue
        reward = (v - entry) * side
        if reward >= min_r * risk:
            cands.append((reward, float(v), c))
    if not cands:
        return None
    _, v, c = min(cands)
    return v, c


def _time_ok(ts: pd.Timestamp, cfg: ScanConfig) -> bool:
    hm = ts.hour + ts.minute / 60
    if cfg.rth_only and not (9.5 <= hm < 15.5):
        return False
    if cfg.no_lunch and 11.5 <= hm < 13.5:
        return False
    return True


UP_TARGETS = ["swing_high", "pdh", "asia_high", "london_high", "kc_upper"]
DN_TARGETS = ["swing_low", "pdl", "asia_low", "london_low", "kc_lower"]


def scan(frame: pd.DataFrame, cfg: ScanConfig | None = None) -> pd.DataFrame:
    """Return a DataFrame of signals (one row per setup firing)."""
    cfg = cfg or ScanConfig()
    buf = cfg.stop_buffer_ticks * TICK
    rows = []
    f = frame
    sweep_low_recent = f["sweep_low"].rolling(cfg.sweep_lookback, min_periods=1).max().astype(bool)
    sweep_high_recent = f["sweep_high"].rolling(cfg.sweep_lookback, min_periods=1).max().astype(bool)
    low_recent = f["low"].rolling(cfg.sweep_lookback, min_periods=1).min()
    high_recent = f["high"].rolling(cfg.sweep_lookback, min_periods=1).max()
    compress = ((f["pat_nr4"] | f["pat_nr7"] | f["pat_inside_bar"]) & f["atr_contracting"])

    # D state: last compression box within lookback
    box_hi = f["high"].where(compress).ffill(limit=cfg.compression_lookback)
    box_lo = f["low"].where(compress).ffill(limit=cfg.compression_lookback)

    for i in range(1, len(f)):
        r = f.iloc[i]
        ts = f.index[i]
        reg = r["regime"]
        if pd.isna(reg) or not _time_ok(ts, cfg):
            continue
        allowed = rg.ALLOWED_SETUPS.get(reg, set())
        if not allowed:
            continue
        atr = r["atr"]
        if pd.isna(atr) or atr <= 0:
            continue
        near = cfg.near_atr * atr
        close = float(r["close"])

        def add(setup: str, side: int, entry: float, stop: float, tgt: tuple[float, str] | None,
                location: str, trigger: str | None, order: str = "market"):
            # widen stops that sit inside normal bar noise, then re-check the target
            if abs(entry - stop) < cfg.min_risk_atr * atr:
                stop = entry - side * cfg.min_risk_atr * atr
                cols_ = UP_TARGETS if side > 0 else DN_TARGETS
                if tgt is not None and tgt[1] != "kc_mid":
                    tgt = _target_for(r, side, entry, stop, cfg.min_r, cols_)
                elif tgt is not None and abs(tgt[0] - entry) < cfg.min_r * abs(entry - stop):
                    tgt = None
            if tgt is None:
                return
            risk = abs(entry - stop)
            if risk <= 0:
                return
            rows.append(dict(time=ts, setup=setup, side="long" if side > 0 else "short",
                             order=order, entry=round(entry / TICK) * TICK,
                             stop=round(stop / TICK) * TICK, target=round(tgt[0] / TICK) * TICK,
                             target_level=tgt[1], planned_r=round(abs(tgt[0] - entry) / risk, 2),
                             risk_pts=round(risk, 2), regime=reg, location=location,
                             trigger=trigger))

        # ---- A: trend continuation pullback --------------------------------
        if "A" in allowed:
            if reg == rg.TREND_UP and r["trigger_long"]:
                locs = []
                if r["low"] <= max(r["ema21"], r["kc_mid"]) + near and close > r["ema21"]:
                    locs.append("21ema/kc_mid")
                if pd.notna(r["bull_fvg_top"]) and r["low"] <= r["bull_fvg_top"] + near and close >= r["bull_fvg_bot"]:
                    locs.append("bull_fvg")
                if locs:
                    stop = min(r["low"], r["bull_fvg_bot"] if "bull_fvg" in locs else r["low"]) - buf
                    add("A", +1, close, stop, _target_for(r, +1, close, stop, cfg.min_r, UP_TARGETS),
                        "+".join(locs), r["trigger_long_name"])
            if reg == rg.TREND_DOWN and r["trigger_short"]:
                locs = []
                if r["high"] >= min(r["ema21"], r["kc_mid"]) - near and close < r["ema21"]:
                    locs.append("21ema/kc_mid")
                if pd.notna(r["bear_fvg_bot"]) and r["high"] >= r["bear_fvg_bot"] - near and close <= r["bear_fvg_top"]:
                    locs.append("bear_fvg")
                if locs:
                    stop = max(r["high"], r["bear_fvg_top"] if "bear_fvg" in locs else r["high"]) + buf
                    add("A", -1, close, stop, _target_for(r, -1, close, stop, cfg.min_r, DN_TARGETS),
                        "+".join(locs), r["trigger_short_name"])

        # ---- B: liquidity sweep reversal -----------------------------------
        if "B" in allowed:
            long_ok = reg != rg.TREND_DOWN   # with-trend sweeps only in a trend
            short_ok = reg != rg.TREND_UP
            if long_ok and sweep_low_recent.iloc[i] and r["trigger_long"] and close > r["open"]:
                lvl = f["sweep_low_level"].iloc[max(0, i - cfg.sweep_lookback + 1): i + 1].dropna()
                stop = float(low_recent.iloc[i]) - buf
                add("B", +1, close, stop, _target_for(r, +1, close, stop, cfg.min_r, UP_TARGETS),
                    f"sweep:{lvl.iloc[-1] if len(lvl) else '?'}", r["trigger_long_name"])
            if short_ok and sweep_high_recent.iloc[i] and r["trigger_short"] and close < r["open"]:
                lvl = f["sweep_high_level"].iloc[max(0, i - cfg.sweep_lookback + 1): i + 1].dropna()
                stop = float(high_recent.iloc[i]) + buf
                add("B", -1, close, stop, _target_for(r, -1, close, stop, cfg.min_r, DN_TARGETS),
                    f"sweep:{lvl.iloc[-1] if len(lvl) else '?'}", r["trigger_short_name"])

        # ---- C: range fade ---------------------------------------------------
        if "C" in allowed and reg == rg.RANGE:
            prev = f.iloc[i - 1]
            # rejection candle on the previous bar at the band, this bar confirms toward the mid
            if prev["trigger_long"] and prev["low"] <= prev["kc_lower"] + 0.1 * atr and close > prev["close"] and close < r["kc_mid"]:
                stop = min(prev["low"], r["low"]) - 0.25 * atr
                t1 = (float(r["kc_mid"]), "kc_mid")
                if (t1[0] - close) >= cfg.min_r * (close - stop):
                    add("C", +1, close, stop, t1, "kc_lower", prev["trigger_long_name"])
            if prev["trigger_short"] and prev["high"] >= prev["kc_upper"] - 0.1 * atr and close < prev["close"] and close > r["kc_mid"]:
                stop = max(prev["high"], r["high"]) + 0.25 * atr
                t1 = (float(r["kc_mid"]), "kc_mid")
                if (close - t1[0]) >= cfg.min_r * (stop - close):
                    add("C", -1, close, stop, t1, "kc_upper", prev["trigger_short_name"])

        # ---- D: compression breakout, limit on retest -------------------------
        if "D" in allowed and pd.notna(box_hi.iloc[i - 1]) and r["adx_rising"]:
            bh, bl = float(box_hi.iloc[i - 1]), float(box_lo.iloc[i - 1])
            if close > bh and f["close"].iloc[i - 1] <= bh and reg != rg.TREND_DOWN:
                entry, stop = bh, bl - buf
                add("D", +1, entry, stop, _target_for(r, +1, entry, stop, cfg.min_r, UP_TARGETS),
                    "compression_box", "close_above_box", order="limit")
            if close < bl and f["close"].iloc[i - 1] >= bl and reg != rg.TREND_UP:
                entry, stop = bl, bh + buf
                add("D", -1, entry, stop, _target_for(r, -1, entry, stop, cfg.min_r, DN_TARGETS),
                    "compression_box", "close_below_box", order="limit")

    cols = ["time", "setup", "side", "order", "entry", "stop", "target", "target_level",
            "planned_r", "risk_pts", "regime", "location", "trigger"]
    return pd.DataFrame(rows, columns=cols)
