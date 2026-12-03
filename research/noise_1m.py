"""Where does NQ 1m noise end? Random-entry excursion study on 5y of 1m bars.

All distances are measured as a fraction of price, then converted to points at
today's price (27,500) so they're usable live. Vol regimes differ, so results
are shown for the last 12 months and for the full sample.
"""
import numpy as np
import pandas as pd

PX_NOW = 27500.0
SRC = "/home/claude/hindsight-finance/silver-bullet-am-session/nq_1m.parquet"

d = pd.read_parquet(SRC)
d = d.rename(columns=str.lower).set_index("datetime_et").sort_index()
d = d[~d.index.duplicated()][["open", "high", "low", "close", "volume"]]
bad = ((d.high < d[["open", "close"]].max(axis=1)) | (d.low > d[["open", "close"]].min(axis=1))).sum()

mins = d.index.hour * 60 + d.index.minute
rth = d[(mins >= 570) & (mins < 960)].copy()  # 09:30-16:00
rth["day"] = rth.index.normalize()
rth["m"] = rth.index.hour * 60 + rth.index.minute

last12 = rth[rth.index >= rth.index.max() - pd.Timedelta(days=365)]
rng = np.random.default_rng(7)
out = []


def p2pts(frac):
    return frac * PX_NOW


# ---------------------------------------------------------------- A/B: stop survival vs theory
def excursion_study(df, n=30000, targets_pts=(20,), stops_pts=(3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30)):
    days = {k: g for k, g in df.groupby("day")}
    keys = list(days)
    res = []
    mae_winners = {t: [] for t in targets_pts}
    for _ in range(n):
        g = days[keys[rng.integers(len(keys))]]
        if len(g) < 60:
            continue
        i = rng.integers(0, len(g) - 30)
        if g["m"].iloc[i] >= 15 * 60 + 30:  # no entries in the last 30 min
            continue
        e = g["close"].iloc[i]
        side = 1 if rng.random() < 0.5 else -1
        hi = g["high"].to_numpy()[i + 1:]
        lo = g["low"].to_numpy()[i + 1:]
        fav = (hi - e) / e if side > 0 else (e - lo) / e     # favourable excursion, per bar
        adv = (e - lo) / e if side > 0 else (hi - e) / e     # adverse excursion, per bar
        cmax_adv = np.maximum.accumulate(adv)
        for t in targets_pts:
            tf = t / PX_NOW
            hit = np.flatnonzero(fav >= tf)
            if len(hit):
                k = hit[0]
                # MAE before the target bar (lower bound) and including it (upper bound)
                prior = cmax_adv[k - 1] if k > 0 else 0.0
                mae_winners[t].append((max(prior, 0.0), max(cmax_adv[k], 0.0)))
            for s in stops_pts:
                sf = s / PX_NOW
                hs = np.flatnonzero(adv >= sf)
                first_s = hs[0] if len(hs) else 10**9
                first_t = hit[0] if len(hit) else 10**9
                if first_t < first_s:
                    r = 1
                elif first_s <= first_t and first_s < 10**9:
                    r = -1  # same bar counts as stop
                else:
                    r = 0
                res.append((t, s, r))
    r = pd.DataFrame(res, columns=["target", "stop", "r"])
    tab = r.groupby(["target", "stop"])["r"].agg(
        p_target=lambda x: (x == 1).mean(), p_stop=lambda x: (x == -1).mean(), unresolved=lambda x: (x == 0).mean()).reset_index()
    tab["theory_p"] = tab["stop"] / (tab["stop"] + tab["target"])
    resolved = tab["p_target"] / (tab["p_target"] + tab["p_stop"])
    tab["p_target_resolved"] = resolved
    tab["noise_penalty"] = tab["p_target_resolved"] - tab["theory_p"]
    maes = {t: np.array(v) for t, v in mae_winners.items()}
    return tab, maes


tab12, mae12 = excursion_study(last12)
taball, maeall = excursion_study(rth)

# ---------------------------------------------------------------- C/D: noise by time of day
def tod(df):
    g = df.copy()
    g["rng_pts"] = p2pts((g.high - g.low) / g.close)
    prev_c = g.groupby("day")["close"].shift(1)
    tr = pd.concat([g.high - g.low, (g.high - prev_c).abs(), (g.low - prev_c).abs()], axis=1).max(axis=1)
    g["tr_pts"] = p2pts(tr / g.close)
    # Kase two-bar true range
    h2 = g.groupby("day")["high"].transform(lambda s: s.rolling(2).max())
    l2 = g.groupby("day")["low"].transform(lambda s: s.rolling(2).min())
    c2 = g.groupby("day")["close"].shift(2)
    tr2 = pd.concat([h2 - l2, (h2 - c2).abs(), (l2 - c2).abs()], axis=1).max(axis=1)
    g["tr2_pts"] = p2pts(tr2 / g.close)
    # Kaufman efficiency ratio, 10 bars
    ch = g.groupby("day")["close"].transform(lambda s: (s - s.shift(10)).abs())
    vol = g.groupby("day")["close"].transform(lambda s: s.diff().abs().rolling(10).sum())
    g["er10"] = ch / vol
    g["bucket"] = (g["m"] // 30) * 30
    agg = g.groupby("bucket").agg(
        med_1m_range=("rng_pts", "median"), med_atr_proxy=("tr_pts", "mean"),
        tr2_mean=("tr2_pts", "mean"), tr2_sd=("tr2_pts", "std"), er10=("er10", "median"))
    agg["devstop_warn"] = agg["tr2_mean"]
    agg["devstop_1"] = agg["tr2_mean"] + 1.0 * agg["tr2_sd"]
    agg["devstop_2.2"] = agg["tr2_mean"] + 2.2 * agg["tr2_sd"]
    agg["devstop_3.6"] = agg["tr2_mean"] + 3.6 * agg["tr2_sd"]
    agg.index = [f"{b // 60:02d}:{b % 60:02d}" for b in agg.index]
    return agg.round(2)


tod12 = tod(last12)

# ---------------------------------------------------------------- E: sweep depth (stop-hunt overshoot)
def sweep_depth(df, look=15, ret_bars=3):
    """Price takes out the low (high) of the prior `look` 1m bars, then closes back
    above (below) it within `ret_bars` bars. How far past the level did it wick?"""
    rows = []
    for _, g in df.groupby("day"):
        h, l, c = g.high.to_numpy(), g.low.to_numpy(), g.close.to_numpy()
        n = len(g)
        for i in range(look, n - ret_bars - 1):
            lvl_lo = l[i - look:i].min()
            lvl_hi = h[i - look:i].max()
            if l[i] < lvl_lo:
                j_end = i + ret_bars
                ext = l[i:j_end + 1].min()
                back = np.flatnonzero(c[i:j_end + 1] > lvl_lo)
                if len(back):
                    rows.append(("low", (lvl_lo - l[i:i + back[0] + 1].min()) / lvl_lo))
            if h[i] > lvl_hi:
                j_end = i + ret_bars
                back = np.flatnonzero(c[i:j_end + 1] < lvl_hi)
                if len(back):
                    rows.append(("high", (h[i:i + back[0] + 1].max() - lvl_hi) / lvl_hi))
    r = pd.DataFrame(rows, columns=["side", "depth"])
    r["pts"] = p2pts(r["depth"])
    return r


sw = sweep_depth(last12)

pd.set_option("display.width", 220)
with open("noise_results.txt", "w") as fh:
    p = lambda *a: print(*a, file=fh)
    p(f"DATA {len(d):,} 1m bars {d.index.min()} -> {d.index.max()}, OHLC-invalid rows {bad}")
    p(f"RTH bars: all {len(rth):,}; last 12 months {len(last12):,} ({last12.index.min().date()} -> {last12.index.max().date()})")
    p(f"Points shown at today's price {PX_NOW:,.0f} (distances scaled by % of price)\n")
    p("A) STOP SURVIVAL, random entry, 20-pt target, LAST 12M (theory = stop/(stop+target) for pure random walk)")
    p(tab12.round(3).to_string(index=False))
    p("\n   same, FULL 5Y")
    p(taball.round(3).to_string(index=False))
    for lab, m in (("LAST 12M", mae12), ("FULL 5Y", maeall)):
        lo, up = m[20][:, 0], m[20][:, 1]
        q = [50, 75, 90, 95]
        p(f"\nB) MAE of eventual 20-pt winners ({lab}, n={len(lo)}), points at today's price")
        p("   percentile  " + "  ".join(f"p{x}" for x in q))
        p("   lower bnd   " + "  ".join(f"{p2pts(np.percentile(lo, x)):.1f}" for x in q))
        p("   upper bnd   " + "  ".join(f"{p2pts(np.percentile(up, x)):.1f}" for x in q))
        for s in (5, 6.25, 8, 10, 12, 15):
            p(f"   share of eventual winners a {s}-pt stop would have killed: {np.mean(up >= s / PX_NOW):.0%} (upper) / {np.mean(lo >= s / PX_NOW):.0%} (lower)")
    p("\nC/D) NOISE BY TIME OF DAY, LAST 12M (points at today's price; DevStop = mean 2-bar TR + k*sd)")
    p(tod12.to_string())
    p(f"\nE) SWEEP OVERSHOOT, LAST 12M: price takes a 15-bar 1m high/low and closes back inside within 3 bars (n={len(sw):,})")
    p("   how far past the level the wick went, points: " + ", ".join(f"p{x}={np.percentile(sw.pts, x):.1f}" for x in (50, 75, 90, 95, 99)))
print(open("noise_results.txt").read())
