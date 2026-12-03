"""Indicators used by the playbook: ATR, ADX, Keltner, MACD, MAs, plus the
experimental composite oscillator from the 1997 SFU thesis.

All functions take a DataFrame with lowercase open/high/low/close(/volume)
columns and return Series/DataFrames aligned to its index. Nothing here looks
ahead: every value at bar t uses bars <= t only.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


# ---------------------------------------------------------------- basics
def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder smoothing (RMA), as used by ATR/ADX/RSI."""
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return wilder(true_range(df), n).rename("atr")


# ---------------------------------------------------------------- ADX
def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    """Returns +DI, -DI and ADX (Wilder)."""
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    tr_s = wilder(true_range(df), n)
    plus_di = 100 * wilder(plus_dm, n) / tr_s
    minus_di = 100 * wilder(minus_dm, n) / tr_s
    denom = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / denom
    adx_ = wilder(dx, n)
    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": adx_})


# ---------------------------------------------------------------- Keltner
def keltner(df: pd.DataFrame, n: int = 20, mult: float = 2.0, atr_n: int = 14) -> pd.DataFrame:
    mid = ema(df["close"], n)
    a = atr(df, atr_n)
    return pd.DataFrame({"kc_mid": mid, "kc_upper": mid + mult * a, "kc_lower": mid - mult * a})


# ---------------------------------------------------------------- MACD
def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def macd_hist_streak(hist: pd.Series) -> pd.Series:
    """Signed count of consecutive histogram bars moving the same way.

    +3 = histogram has risen 3 bars in a row; -2 = fallen 2 in a row.
    STTS rule: go with the histogram after 3 same-direction bars away from zero,
    exit when it makes 1 bar against you.
    """
    d = np.sign(hist.diff()).fillna(0).astype(int)
    out = np.zeros(len(d), dtype=int)
    vals = d.to_numpy()
    for i in range(len(vals)):
        if vals[i] == 0:
            out[i] = 0
        elif i > 0 and np.sign(out[i - 1]) == vals[i]:
            out[i] = out[i - 1] + vals[i]
        else:
            out[i] = vals[i]
    return pd.Series(out, index=hist.index, name="macd_streak")


# ---------------------------------------------------------------- oscillators
def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = wilder(delta.clip(lower=0), n)
    loss = wilder(-delta.clip(upper=0), n)
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0).where(gain.notna())


def stochastic_k(df: pd.DataFrame, n: int = 9) -> pd.Series:
    lo = df["low"].rolling(n, min_periods=n).min()
    hi = df["high"].rolling(n, min_periods=n).max()
    return 100 * (df["close"] - lo) / (hi - lo).replace(0, np.nan)


def momentum(close: pd.Series, n: int = 9) -> pd.Series:
    return close - close.shift(n)


def thesis_composite(df: pd.DataFrame, n: int = 9, m: int = 6, q: int = 2) -> pd.Series:
    """EXPERIMENTAL. Aldea (1997) composite:
        SMA_q( Stoch_n,m * (RSI_n + MACD_hist) / Momentum_n * Volume )

    Built and tuned on daily crude oil futures. The division by momentum blows
    up near zero, so values are clipped. Kept only so you can backtest it; the
    playbook does not use it for decisions.
    """
    k = stochastic_k(df, n)
    d = k.rolling(m, min_periods=m).mean()  # the thesis's %D over m periods
    mom = momentum(df["close"], n).replace(0, np.nan)
    vol = df["volume"] if "volume" in df else pd.Series(1.0, index=df.index)
    raw = d * (rsi(df["close"], n) + macd(df["close"])["macd_hist"]) / mom * vol
    lim = raw.abs().rolling(200, min_periods=20).quantile(0.99)
    raw = raw.clip(-lim, lim)
    return raw.rolling(q, min_periods=q).mean().rename("thesis_composite")


# ---------------------------------------------------------------- bundle
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Append every indicator column the regime/signal layers need."""
    out = df.copy()
    out["atr"] = atr(out, 14)
    out["atr_avg10"] = sma(out["atr"], 10)
    out = out.join(adx(out, 14))
    out = out.join(keltner(out, 20, 2.0, 14))
    out = out.join(macd(out["close"]))
    out["macd_streak"] = macd_hist_streak(out["macd_hist"])
    out["ema8"] = ema(out["close"], 8)
    out["ema21"] = ema(out["close"], 21)
    return out
