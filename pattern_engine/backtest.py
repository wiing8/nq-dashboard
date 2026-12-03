"""Two measurement tools, so the cheat-sheet hit rates can be checked on NQ:

1. pattern_stats(): for every candle pattern, how often price reached
   +k*ATR in the pattern's direction before -k*ATR, within N bars.
2. simulate(): runs scanner signals as bracket orders and reports R results.
   If stop and target are both inside one bar, it counts as a LOSS
   (conservative; you can't know the intrabar order from OHLC).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .candles import PATTERNS


def pattern_stats(frame: pd.DataFrame, k_atr: float = 1.0, horizon: int = 12) -> pd.DataFrame:
    h, l, c = frame["high"].to_numpy(), frame["low"].to_numpy(), frame["close"].to_numpy()
    atr = frame["atr"].to_numpy()
    n = len(frame)
    rows = []
    for name, meta in PATTERNS.items():
        col = f"pat_{name}"
        if col not in frame or meta.direction == 0:
            continue
        idx = np.flatnonzero(frame[col].to_numpy())
        wins = losses = undecided = 0
        for i in idx:
            if np.isnan(atr[i]) or i + 1 >= n:
                continue
            d = meta.direction
            up = c[i] + k_atr * atr[i]
            dn = c[i] - k_atr * atr[i]
            outcome = 0
            for j in range(i + 1, min(n, i + 1 + horizon)):
                hit_up, hit_dn = h[j] >= up, l[j] <= dn
                if hit_up and hit_dn:
                    outcome = -1  # ambiguous bar: count against the pattern
                    break
                if hit_up:
                    outcome = 1 if d > 0 else -1
                    break
                if hit_dn:
                    outcome = 1 if d < 0 else -1
                    break
            if outcome > 0:
                wins += 1
            elif outcome < 0:
                losses += 1
            else:
                undecided += 1
        decided = wins + losses
        rows.append(dict(pattern=name, role=meta.role, direction="bull" if meta.direction > 0 else "bear",
                         occurrences=len(idx), decided=decided,
                         nq_hit_rate=round(wins / decided, 3) if decided else np.nan,
                         book_hit_rate=meta.hit_rate, undecided=undecided))
    return pd.DataFrame(rows).sort_values(["role", "nq_hit_rate"], ascending=[True, False])


def simulate(frame: pd.DataFrame, signals: pd.DataFrame, max_hold: int = 60,
             retest_bars: int = 3, one_at_a_time: bool = True) -> pd.DataFrame:
    """Return one row per signal with fill status and result in R."""
    if signals.empty:
        return signals.assign(filled=[], exit_time=[], exit_price=[], result_r=[], exit_reason=[])
    pos = {t: i for i, t in enumerate(frame.index)}
    h, l, c = frame["high"].to_numpy(), frame["low"].to_numpy(), frame["close"].to_numpy()
    n = len(frame)
    out = []
    busy_until = -1
    for s in signals.itertuples(index=False):
        i = pos[s.time]
        rec = dict(s._asdict(), filled=False, exit_time=pd.NaT, exit_price=np.nan,
                   result_r=np.nan, exit_reason="")
        if one_at_a_time and i <= busy_until:
            rec["exit_reason"] = "skipped_in_trade"
            out.append(rec)
            continue
        side = 1 if s.side == "long" else -1
        risk = abs(s.entry - s.stop)
        # fill
        start = i + 1
        if s.order == "limit":
            fill_bar = None
            for j in range(i + 1, min(n, i + 1 + retest_bars)):
                if (side > 0 and l[j] <= s.entry) or (side < 0 and h[j] >= s.entry):
                    fill_bar = j
                    break
            if fill_bar is None:
                rec["exit_reason"] = "not_filled"
                out.append(rec)
                continue
            start = fill_bar  # the fill bar itself can also stop out
        rec["filled"] = True
        exit_j, exit_px, reason = None, None, "time"
        for j in range(start, min(n, start + max_hold)):
            hit_stop = (l[j] <= s.stop) if side > 0 else (h[j] >= s.stop)
            hit_tgt = (h[j] >= s.target) if side > 0 else (l[j] <= s.target)
            if s.order == "limit" and j == start:
                hit_tgt = hit_tgt and False  # don't assume fill-then-target in one bar
            if hit_stop:
                exit_j, exit_px, reason = j, s.stop, "stop"
                break
            if hit_tgt:
                exit_j, exit_px, reason = j, s.target, "target"
                break
        if exit_j is None:
            exit_j = min(n - 1, start + max_hold - 1)
            exit_px = c[exit_j]
        rec.update(exit_time=frame.index[exit_j], exit_price=exit_px, exit_reason=reason,
                   result_r=round((exit_px - s.entry) * side / risk, 2))
        busy_until = exit_j
        out.append(rec)
    return pd.DataFrame(out)


def summarize(trades: pd.DataFrame) -> pd.DataFrame:
    t = trades[trades["filled"]]
    if t.empty:
        return pd.DataFrame()

    def agg(g: pd.DataFrame) -> pd.Series:
        r = g["result_r"]
        eq = r.cumsum()
        dd = (eq - eq.cummax()).min()
        return pd.Series(dict(trades=len(r), win_rate=round((r > 0).mean(), 3),
                              avg_r=round(r.mean(), 2), total_r=round(r.sum(), 2),
                              max_dd_r=round(dd, 2)))

    by_setup = t.groupby("setup").apply(agg, include_groups=False)
    by_setup.loc["ALL"] = agg(t)
    return by_setup
