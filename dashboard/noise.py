"""Live 1m noise metrics (§6.2). All distances in points."""
from __future__ import annotations

import numpy as np
import pandas as pd

BASE_PRICE = 27500.0


def load_baseline(cfg: dict) -> pd.DataFrame:
    """Baseline table from config: index 'HH:MM' window start, columns at BASE price."""
    n = cfg.get("noise", {})
    rows = {k: v for k, v in n.get("baseline", {}).items()}
    df = pd.DataFrame.from_dict(rows, orient="index",
                                columns=["median_range", "kase_warn", "devstop_1", "devstop_2_2"])
    df.index = df.index.astype(str)
    return df


def scaled_baseline(cfg: dict, price: float) -> pd.DataFrame:
    base = float(cfg.get("noise", {}).get("baseline_price", BASE_PRICE))
    return load_baseline(cfg) * (price / base)


def window_key(ts: pd.Timestamp) -> str:
    m = (ts.hour * 60 + ts.minute) // 30 * 30
    return f"{m // 60:02d}:{m % 60:02d}"


def kase_tr2(df: pd.DataFrame) -> pd.Series:
    h2 = df["high"].rolling(2).max()
    l2 = df["low"].rolling(2).min()
    c2 = df["close"].shift(2)
    return pd.concat([h2 - l2, (h2 - c2).abs(), (l2 - c2).abs()], axis=1).max(axis=1)


def wilder_atr(df: pd.DataFrame, n: int = 14) -> float:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return float(tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean().iloc[-1])


def er(close: pd.Series, n: int = 10) -> float:
    c = close.iloc[-(n + 1):]
    if len(c) < n + 1:
        return float("nan")
    vol = c.diff().abs().sum()
    return float(abs(c.iloc[-1] - c.iloc[0]) / vol) if vol > 0 else 0.0


def compute(df: pd.DataFrame, cfg: dict) -> dict:
    """df: closed 1m bars (open/high/low/close), last row = newest closed bar."""
    n = cfg.get("noise", {})
    price = float(df["close"].iloc[-1])
    ts = df.index[-1]
    avg20 = float((df["high"] - df["low"]).iloc[-20:].mean())
    tr2 = kase_tr2(df.iloc[-32:]).iloc[-30:].dropna()
    m, sd = float(tr2.mean()), float(tr2.std())
    dev = {k: m + mult * sd for k, mult in (("warn", 0.0), ("1", 1.0), ("2.2", 2.2), ("3.6", 3.6))}
    base = scaled_baseline(cfg, price)
    key = window_key(ts)
    row = base.loc[key] if key in base.index else None
    tod = avg20 / float(row["median_range"]) if row is not None else None
    pscale = price / float(n.get("baseline_price", BASE_PRICE))
    sweep = {k: float(v) * (tod if tod is not None else 1.0) * pscale
             for k, v in n.get("sweep_overshoot", {}).items()}
    return {
        "ts": ts, "price": price,
        "avg_range_20": avg20,
        "atr14_1m": wilder_atr(df.iloc[-200:]),
        "tr2_mean": m, "tr2_sd": sd,
        "devstop_warn": dev["warn"], "devstop_1": dev["1"], "devstop_2_2": dev["2.2"], "devstop_3_6": dev["3.6"],
        "stop_floor": float(n.get("stop_floor_mult", 1.5)) * avg20,
        "window": key if row is not None else None,
        "baseline": None if row is None else {k: float(v) for k, v in row.items()},
        "tod_ratio": tod,
        "sweep_overshoot": sweep,
        "er10": er(df["close"]),
    }


def extra(engine, state) -> dict:
    return {"noise": compute(engine.store.frame().iloc[-300:], engine.cfg)}
