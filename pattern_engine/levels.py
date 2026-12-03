"""Liquidity levels and locations: prior-day high/low, Asia/London session
ranges, confirmed swing highs/lows, sweeps, and fair value gaps.

Times are US/Eastern. A futures "trading day" runs 18:00 -> 17:00 ET and is
labelled by the calendar date it ends on. Every level is only exposed on bars
AFTER it is fully known, so nothing here leaks future data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

ET = "America/New_York"

# (start, end) in ET hours, end exclusive. Asia/London per common ICT usage.
SESSIONS = {
    "asia": (20, 24),
    "london": (2, 5),
}


def to_et(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy indexed in US/Eastern. Naive indexes are assumed ET."""
    out = df.copy()
    idx = pd.DatetimeIndex(out.index)
    out.index = idx.tz_localize(ET) if idx.tz is None else idx.tz_convert(ET)
    return out


def trade_date(idx: pd.DatetimeIndex) -> pd.Series:
    """18:00 ET onward belongs to the next day's session."""
    shifted = idx + pd.Timedelta(hours=6)
    return pd.Series(shifted.normalize().tz_localize(None), index=idx)


def prior_day_levels(df: pd.DataFrame) -> pd.DataFrame:
    td = trade_date(df.index)
    daily = df.groupby(td.values).agg(day_high=("high", "max"), day_low=("low", "min"))
    prev = daily.shift(1)
    return pd.DataFrame({
        "pdh": td.map(prev["day_high"]).to_numpy(),
        "pdl": td.map(prev["day_low"]).to_numpy(),
    }, index=df.index)


def session_levels(df: pd.DataFrame) -> pd.DataFrame:
    """Asia and London high/low for the current trading day, exposed only once
    the session has closed."""
    td = trade_date(df.index)
    hours = df.index.hour + df.index.minute / 60.0
    out = pd.DataFrame(index=df.index)
    for name, (start, end) in SESSIONS.items():
        in_sess = (hours >= start) & (hours < end)
        sub = df[in_sess]
        g = sub.groupby(td[in_sess].values).agg(hi=("high", "max"), lo=("low", "min"))
        hi = td.map(g["hi"])
        lo = td.map(g["lo"])
        # known only after the session ends, within the same trading day
        if end == 24:  # asia ends at midnight; trading day continues until 17:00
            known = (hours < 17) | (hours >= 24)
        else:
            known = (hours >= end) & (hours < 18)
        out[f"{name}_high"] = hi.where(known).to_numpy()
        out[f"{name}_low"] = lo.where(known).to_numpy()
    return out


def swings(df: pd.DataFrame, k: int = 2) -> pd.DataFrame:
    """Fractal swings: bar j is a swing high if its high is the max of
    j-k..j+k. It is only CONFIRMED at bar j+k, so values are shifted by k."""
    h, l = df["high"], df["low"]
    win = 2 * k + 1
    is_sh = h == h.rolling(win, center=True, min_periods=win).max()
    is_sl = l == l.rolling(win, center=True, min_periods=win).min()
    sh = h.where(is_sh).shift(k).ffill()
    sl = l.where(is_sl).shift(k).ffill()
    return pd.DataFrame({"swing_high": sh, "swing_low": sl}, index=df.index)


LIQ_HIGHS = ["pdh", "asia_high", "london_high", "swing_high"]
LIQ_LOWS = ["pdl", "asia_low", "london_low", "swing_low"]


def sweeps(df: pd.DataFrame, lv: pd.DataFrame) -> pd.DataFrame:
    """A sweep = wick beyond a level known BEFORE this bar, close back inside.
    Returns flags plus the name of the swept level and the sweep extreme."""
    prev = lv.shift(1)
    sweep_low_name = pd.Series(np.nan, index=df.index, dtype=object)
    sweep_high_name = pd.Series(np.nan, index=df.index, dtype=object)
    for col in LIQ_LOWS:
        hit = (df["low"] < prev[col]) & (df["close"] > prev[col])
        sweep_low_name = sweep_low_name.where(sweep_low_name.notna() | ~hit, col)
    for col in LIQ_HIGHS:
        hit = (df["high"] > prev[col]) & (df["close"] < prev[col])
        sweep_high_name = sweep_high_name.where(sweep_high_name.notna() | ~hit, col)
    return pd.DataFrame({
        "sweep_low": sweep_low_name.notna(),
        "sweep_low_level": sweep_low_name,
        "sweep_high": sweep_high_name.notna(),
        "sweep_high_level": sweep_high_name,
    }, index=df.index)


def fvgs(df: pd.DataFrame, max_age: int = 60) -> pd.DataFrame:
    """Most recent UNFILLED bullish and bearish 3-bar fair value gaps as of
    each bar. Bullish FVG at bar i: low[i] > high[i-2]; zone = [high[i-2], low[i]].
    A gap is retired once a close goes through its far edge, or after max_age bars.
    """
    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    n = len(df)
    bull_top = np.full(n, np.nan); bull_bot = np.full(n, np.nan)
    bear_top = np.full(n, np.nan); bear_bot = np.full(n, np.nan)
    bulls: list[tuple[int, float, float]] = []  # (born, bottom, top)
    bears: list[tuple[int, float, float]] = []
    for i in range(n):
        # retire filled/aged gaps using this bar's close
        bulls = [g for g in bulls if c[i] >= g[1] and i - g[0] <= max_age]
        bears = [g for g in bears if c[i] <= g[2] and i - g[0] <= max_age]
        if i >= 2:
            if l[i] > h[i - 2]:
                bulls.append((i, h[i - 2], l[i]))
            if h[i] < l[i - 2]:
                bears.append((i, h[i], l[i - 2]))
        if bulls:
            bull_bot[i], bull_top[i] = bulls[-1][1], bulls[-1][2]
        if bears:
            bear_bot[i], bear_top[i] = bears[-1][1], bears[-1][2]
    return pd.DataFrame({"bull_fvg_bot": bull_bot, "bull_fvg_top": bull_top,
                         "bear_fvg_bot": bear_bot, "bear_fvg_top": bear_top}, index=df.index)


def add_levels(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    lv = pd.concat([prior_day_levels(out), session_levels(out), swings(out)], axis=1)
    out = out.join(lv)
    out = out.join(sweeps(out, lv))
    out = out.join(fvgs(out))
    return out
