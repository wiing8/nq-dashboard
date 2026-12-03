"""Candlestick pattern detection (vectorised, no lookahead).

Each detector returns a boolean Series that is True on the bar that COMPLETES
the pattern. Per Fidelity/Bulkowski a pattern is only "activated" when the
next bar breaks its high (long) or low (short); `activated()` gives that.

PATTERNS maps every column name to its direction, its role in the playbook,
and the historical hit rate from the GFF cheat sheet where one exists
(daily stock data, so treat it as a ranking, not an NQ probability).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class PatternMeta:
    direction: int          # +1 bullish, -1 bearish, 0 neutral
    role: str               # "trigger" | "context" | "ignore"
    hit_rate: float | None  # GFF historical accuracy in the pattern's own direction
    note: str = ""


PATTERNS: dict[str, PatternMeta] = {
    # single candle
    "pin_bull":          PatternMeta(+1, "trigger", None, "hammer/pin bar; only at a level"),
    "takuri":            PatternMeta(+1, "trigger", 0.66),
    "pin_bear":          PatternMeta(-1, "trigger", None, "shooting star/pin bar; only at a level"),
    "hanging_man":       PatternMeta(-1, "ignore", 0.41, "continued up 59%"),
    "belt_hold_bull":    PatternMeta(+1, "trigger", 0.71),
    "belt_hold_bear":    PatternMeta(-1, "trigger", 0.68),
    "marubozu_bull":     PatternMeta(+1, "context", None, "displacement"),
    "marubozu_bear":     PatternMeta(-1, "context", None, "displacement"),
    "doji":              PatternMeta(0, "context", 0.50),
    "dragonfly_doji":    PatternMeta(+1, "context", 0.50),
    "gravestone_doji":   PatternMeta(-1, "context", 0.51),
    # two candle
    "engulfing_bull":    PatternMeta(+1, "trigger", 0.63),
    "engulfing_bear":    PatternMeta(-1, "trigger", 0.79),
    "piercing":          PatternMeta(+1, "trigger", 0.64),
    "dark_cloud":        PatternMeta(-1, "trigger", 0.60),
    "above_stomach":     PatternMeta(+1, "trigger", 0.66),
    "below_stomach":     PatternMeta(-1, "trigger", 0.60),
    "harami_bull":       PatternMeta(+1, "ignore", 0.53, "coin flip; trade as inside bar"),
    "harami_bear":       PatternMeta(-1, "ignore", 0.47, "continued up 53%"),
    "inside_bar":        PatternMeta(0, "context", None, "trade the breakout"),
    "ib_false_break_bull": PatternMeta(+1, "trigger", None, "stop hunt below mother bar"),
    "ib_false_break_bear": PatternMeta(-1, "trigger", None, "stop hunt above mother bar"),
    "tweezer_top":       PatternMeta(-1, "context", None, "equal highs = liquidity"),
    "tweezer_bottom":    PatternMeta(+1, "context", None, "equal lows = liquidity"),
    # three candle
    "morning_star":      PatternMeta(+1, "trigger", None),
    "evening_star":      PatternMeta(-1, "trigger", None),
    "three_inside_up":   PatternMeta(+1, "trigger", 0.65),
    "three_inside_down": PatternMeta(-1, "trigger", 0.60),
    "three_white_soldiers": PatternMeta(+1, "context", None, "confirmation, late entry"),
    "three_black_crows": PatternMeta(-1, "context", 0.78, "confirmation, late entry"),
    # volatility
    "nr4":               PatternMeta(0, "context", None, "compression"),
    "nr7":               PatternMeta(0, "context", None, "compression"),
}


def _parts(df: pd.DataFrame) -> dict[str, pd.Series]:
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    upper = h - pd.concat([o, c], axis=1).max(axis=1)
    lower = pd.concat([o, c], axis=1).min(axis=1) - l
    bull = c > o
    bear = c < o
    # local context: average body over the last 10 bars (excluding this one)
    avg_body = body.shift(1).rolling(10, min_periods=5).mean()
    long_body = body > 1.2 * avg_body
    small_body = body < 0.5 * avg_body
    # prior short-term trend: close vs close 5 bars before the pattern started
    prior_up = c.shift(1) > c.shift(6)
    prior_down = c.shift(1) < c.shift(6)
    mid = (o + c) / 2
    return dict(o=o, h=h, l=l, c=c, body=body, rng=rng, upper=upper, lower=lower,
                bull=bull, bear=bear, long_body=long_body, small_body=small_body,
                prior_up=prior_up, prior_down=prior_down, mid=mid)


def detect(df: pd.DataFrame) -> pd.DataFrame:
    """Return one boolean column per pattern in PATTERNS."""
    p = _parts(df)
    o, h, l, c = p["o"], p["h"], p["l"], p["c"]
    body, rng, up, lo = p["body"], p["rng"], p["upper"], p["lower"]
    bull, bear = p["bull"], p["bear"]
    o1, h1, l1, c1 = o.shift(1), h.shift(1), l.shift(1), c.shift(1)
    o2, h2, l2, c2 = o.shift(2), h.shift(2), l.shift(2), c.shift(2)
    body1, body2 = body.shift(1), body.shift(2)
    bull1, bear1 = bull.shift(1, fill_value=False), bear.shift(1, fill_value=False)
    bull2, bear2 = bull.shift(2, fill_value=False), bear.shift(2, fill_value=False)
    mid1, mid2 = p["mid"].shift(1), p["mid"].shift(2)
    long1 = p["long_body"].shift(1, fill_value=False)
    long2 = p["long_body"].shift(2, fill_value=False)
    small1 = p["small_body"].shift(1, fill_value=False)
    tol = 0.05 * rng.rolling(10, min_periods=1).mean()  # "same price" tolerance

    out: dict[str, pd.Series] = {}

    # --- single candle -------------------------------------------------
    hammer_shape = (lo >= 2 * body) & (up <= 0.5 * body.clip(lower=1e-9) + 0.1 * rng) & (body > 0) \
        & ((pd.concat([o, c], axis=1).min(axis=1) - l) / rng >= 0.6)
    star_shape = (up >= 2 * body) & (lo <= 0.5 * body.clip(lower=1e-9) + 0.1 * rng) & (body > 0) \
        & ((h - pd.concat([o, c], axis=1).max(axis=1)) / rng >= 0.6)
    out["pin_bull"] = hammer_shape & p["prior_down"]
    out["takuri"] = out["pin_bull"] & (lo >= 3 * body)
    out["pin_bear"] = star_shape & p["prior_up"]
    out["hanging_man"] = hammer_shape & p["prior_up"]
    out["belt_hold_bull"] = bull & p["long_body"] & ((o - l) <= 0.05 * rng) & p["prior_down"]
    out["belt_hold_bear"] = bear & p["long_body"] & ((h - o) <= 0.05 * rng) & p["prior_up"]
    marubozu = p["long_body"] & (up <= 0.05 * rng) & (lo <= 0.05 * rng)
    out["marubozu_bull"] = marubozu & bull
    out["marubozu_bear"] = marubozu & bear
    doji = body <= 0.1 * rng
    out["doji"] = doji
    out["dragonfly_doji"] = doji & (up <= 0.1 * rng) & (lo >= 0.6 * rng)
    out["gravestone_doji"] = doji & (lo <= 0.1 * rng) & (up >= 0.6 * rng)

    # --- two candle ----------------------------------------------------
    hi_b, lo_b = pd.concat([o, c], axis=1).max(axis=1), pd.concat([o, c], axis=1).min(axis=1)
    hi_b1, lo_b1 = hi_b.shift(1), lo_b.shift(1)
    out["engulfing_bull"] = bear1 & bull & (hi_b >= hi_b1) & (lo_b <= lo_b1) & (body > body1) & p["prior_down"]
    out["engulfing_bear"] = bull1 & bear & (hi_b >= hi_b1) & (lo_b <= lo_b1) & (body > body1) & p["prior_up"]
    out["piercing"] = bear1 & long1 & bull & (o < c1) & (c > mid1) & (c < o1)
    out["dark_cloud"] = bull1 & long1 & bear & (o > c1) & (c < mid1) & (c > o1)
    out["above_stomach"] = bear1 & bull & (o >= mid1) & (c >= mid1) & p["prior_down"] & ~out["engulfing_bull"]
    out["below_stomach"] = bull1 & bear & (o <= mid1) & (c <= mid1) & p["prior_up"] & ~out["engulfing_bear"]
    inside_body = (hi_b < hi_b1) & (lo_b > lo_b1)
    out["harami_bull"] = bear1 & long1 & bull & inside_body
    out["harami_bear"] = bull1 & long1 & bear & inside_body
    out["inside_bar"] = (h < h1) & (l > l1)
    # inside-bar false breakout: bar i-1 was inside bar i-2 (the mother);
    # bar i pokes beyond the mother's range and closes back inside it.
    ib_prev = (h1 < h2) & (l1 > l2)
    out["ib_false_break_bull"] = ib_prev & (l < l2) & (c > l2) & (c < h2)
    out["ib_false_break_bear"] = ib_prev & (h > h2) & (c < h2) & (c > l2)
    out["tweezer_top"] = ((h - h1).abs() <= tol) & bull1 & bear & p["prior_up"]
    out["tweezer_bottom"] = ((l - l1).abs() <= tol) & bear1 & bull & p["prior_down"]

    # --- three candle --------------------------------------------------
    out["morning_star"] = bear2 & long2 & small1 & (hi_b1 < c2 + 0.25 * body2) & bull & (c > mid2)
    out["evening_star"] = bull2 & long2 & small1 & (lo_b1 > c2 - 0.25 * body2) & bear & (c < mid2)
    harami_bull_prev = out["harami_bull"].shift(1, fill_value=False)
    harami_bear_prev = out["harami_bear"].shift(1, fill_value=False)
    out["three_inside_up"] = harami_bull_prev & (c > o2)
    out["three_inside_down"] = harami_bear_prev & (c < o2)
    close_near_high = (h - c) <= 0.25 * rng
    close_near_low = (c - l) <= 0.25 * rng
    out["three_white_soldiers"] = (bull & bull1 & bull2 & (c > c1) & (c1 > c2)
                                   & close_near_high & close_near_high.shift(1, fill_value=False)
                                   & close_near_high.shift(2, fill_value=False)
                                   & p["long_body"] & long1 & long2)
    out["three_black_crows"] = (bear & bear1 & bear2 & (c < c1) & (c1 < c2)
                                & close_near_low & close_near_low.shift(1, fill_value=False)
                                & close_near_low.shift(2, fill_value=False)
                                & p["long_body"] & long1 & long2)

    # --- volatility ----------------------------------------------------
    r = df["high"] - df["low"]
    out["nr4"] = r < r.shift(1).rolling(3, min_periods=3).min()
    out["nr7"] = r < r.shift(1).rolling(6, min_periods=6).min()

    res = pd.DataFrame(out, index=df.index).fillna(False).astype(bool)
    return res[list(PATTERNS)]


def activated(df: pd.DataFrame, patterns: pd.DataFrame) -> pd.DataFrame:
    """True on the bar AFTER a pattern if that bar breaks it in the pattern's
    direction (bullish: high > pattern high; bearish: low < pattern low).
    Neutral patterns are activated by a break either way."""
    h_prev, l_prev = df["high"].shift(1), df["low"].shift(1)
    up_break = df["high"] > h_prev
    dn_break = df["low"] < l_prev
    out = {}
    for name, meta in PATTERNS.items():
        prev = patterns[name].shift(1, fill_value=False)
        if meta.direction > 0:
            out[name] = prev & up_break
        elif meta.direction < 0:
            out[name] = prev & dn_break
        else:
            out[name] = prev & (up_break | dn_break)
    return pd.DataFrame(out, index=df.index)


def triggers(patterns: pd.DataFrame) -> pd.DataFrame:
    """Collapse trigger-role patterns into trigger_long / trigger_short flags
    plus the name of the pattern that fired."""
    longs = [k for k, m in PATTERNS.items() if m.role == "trigger" and m.direction > 0]
    shorts = [k for k, m in PATTERNS.items() if m.role == "trigger" and m.direction < 0]

    def first_name(cols: list[str]) -> pd.Series:
        sub = patterns[cols]
        name = sub.idxmax(axis=1).where(sub.any(axis=1))
        return name

    return pd.DataFrame({
        "trigger_long": patterns[longs].any(axis=1),
        "trigger_short": patterns[shorts].any(axis=1),
        "trigger_long_name": first_name(longs),
        "trigger_short_name": first_name(shorts),
    }, index=patterns.index)
