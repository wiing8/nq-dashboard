"""Regime filter from the playbook: TREND_UP / TREND_DOWN / RANGE / CHOP /
TRANSITION / NEWS_LOCK. The regime decides which setups are allowed; it never
picks a direction on its own.
"""
from __future__ import annotations

from typing import Iterable

import numpy as np
import pandas as pd

TREND_UP, TREND_DOWN = "TREND_UP", "TREND_DOWN"
RANGE, CHOP, TRANSITION, NEWS_LOCK = "RANGE", "CHOP", "TRANSITION", "NEWS_LOCK"

ALLOWED_SETUPS = {
    TREND_UP: {"A", "B", "D"},
    TREND_DOWN: {"A", "B", "D"},
    RANGE: {"B", "C"},
    TRANSITION: {"B", "D"},
    CHOP: set(),
    NEWS_LOCK: set(),
}


def ema_cross_count(close: pd.Series, ema21: pd.Series, lookback: int = 12) -> pd.Series:
    side = np.sign(close - ema21)
    flips = (side != side.shift(1)) & side.shift(1).notna() & (side != 0)
    return flips.astype(int).rolling(lookback, min_periods=1).sum()


def news_mask(index: pd.DatetimeIndex, events: Iterable[pd.Timestamp] | None,
              minutes: int = 5) -> pd.Series:
    """True for bars within +/- `minutes` of any release time."""
    mask = pd.Series(False, index=index)
    if not events:
        return mask
    tz = index.tz
    for ev in events:
        ev = pd.Timestamp(ev)
        if tz is not None:
            ev = ev.tz_localize(tz) if ev.tz is None else ev.tz_convert(tz)
        lo, hi = ev - pd.Timedelta(minutes=minutes), ev + pd.Timedelta(minutes=minutes)
        mask |= (index >= lo) & (index <= hi)
    return mask


def classify(df: pd.DataFrame, news_events: Iterable[pd.Timestamp] | None = None,
             adx_trend: float = 25.0, adx_range: float = 20.0) -> pd.DataFrame:
    """Needs columns from indicators.add_indicators(). Returns regime plus the
    flags that produced it so the dashboard can show *why*."""
    a = df["adx"]
    adx_rising = a > a.shift(3)
    adx_fast_rise = (a - a.shift(5) >= 10) & (a.shift(5) < adx_trend - 3)
    outside_up = (df["close"] > df["kc_upper"]).rolling(10, min_periods=1).max().astype(bool)
    outside_dn = (df["close"] < df["kc_lower"]).rolling(10, min_periods=1).max().astype(bool)
    crosses = ema_cross_count(df["close"], df["ema21"])
    atr_contracting = df["atr"] < df["atr_avg10"]
    above = df["close"] > df["ema21"]

    trend_ok = ((a > adx_trend) & (adx_rising | (a > 30))) & (crosses <= 1)
    regime = pd.Series(TRANSITION, index=df.index, dtype=object)
    regime[(a < adx_range)] = RANGE
    regime[(a < adx_range) & atr_contracting & (crosses >= 3)] = CHOP
    regime[trend_ok & outside_up & above] = TREND_UP
    regime[trend_ok & outside_dn & ~above] = TREND_DOWN
    regime[a.isna()] = np.nan
    regime[news_mask(df.index, news_events)] = NEWS_LOCK

    return pd.DataFrame({
        "regime": regime,
        "adx_rising": adx_rising,
        "adx_fast_rise": adx_fast_rise,
        "ema_crosses_12": crosses,
        "atr_contracting": atr_contracting,
    }, index=df.index)
