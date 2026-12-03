"""Backtest the NQ Funded Playbook (pattern_engine) on real NQ 5m bars and
simulate the one-day $500 / $1,500 challenge."""
import json
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "/home/claude/pattern_engine")
from pattern_engine import analyze, scan, backtest, ScanConfig  # noqa: E402

DATA = "/home/claude/sxy999215/nq-market-data/full_nq_m5.json"
NEWS = "/home/claude/sharifndlovu123/trading-ict/v1/ict_engine/news/us_calendar.csv"
COST_PTS = 0.5  # slippage + commission, round trip, in NQ points

raw = pd.DataFrame(json.load(open(DATA)))
raw.index = pd.to_datetime(raw["datetime"]).dt.tz_localize("UTC").dt.tz_convert("America/New_York")
bars = raw[["open", "high", "low", "close", "volume"]].sort_index()
bars = bars[~bars.index.duplicated()]

news = pd.read_csv(NEWS)
news["ts"] = pd.to_datetime(news["ts"], utc=True).dt.tz_convert("America/New_York")
ev = news.loc[news["impact"] == "high", "ts"]
ev = ev[(ev >= bars.index[0]) & (ev <= bars.index[-1])].tolist()

frame = analyze(bars, news_events=ev)
out = {"bars": len(frame), "start": str(frame.index[0]), "end": str(frame.index[-1]),
       "days": int(frame.index.normalize().nunique()), "news_events": len(ev)}

regime_share = frame["regime"].value_counts(normalize=True).round(3)
rth = frame.between_time("09:30", "15:59")
regime_rth = rth["regime"].value_counts(normalize=True).round(3)


def run(cfg, label):
    s = scan(frame, cfg)
    t = backtest.simulate(frame, s, max_hold=48)
    f = t[t["filled"]].copy()
    if f.empty:
        return s, t, f
    f["net_r"] = f["result_r"] - COST_PTS / f["risk_pts"]
    f["hour"] = pd.to_datetime(f["time"]).dt.hour + pd.to_datetime(f["time"]).dt.minute / 60
    f["label"] = label
    return s, t, f


def stats(f):
    if f.empty:
        return pd.Series(dict(trades=0))
    r = f["net_r"]
    eq = r.cumsum()
    return pd.Series(dict(trades=len(r), win_rate=round((r > 0).mean(), 3), avg_r=round(r.mean(), 3),
                          total_r=round(r.sum(), 1), max_dd_r=round((eq - eq.cummax()).min(), 1),
                          avg_risk_pts=round(f["risk_pts"].mean(), 1), avg_planned_r=round(f["planned_r"].mean(), 2)))


variants = {
    "default (24h, no lunch)": ScanConfig(),
    "RTH only 09:30-15:30": ScanConfig(rth_only=True),
    "RTH, min 3.3R": ScanConfig(rth_only=True, min_r=3.3),
}
summary = {}
trades_all = {}
for name, cfg in variants.items():
    s, t, f = run(cfg, name)
    trades_all[name] = f
    by_setup = f.groupby("setup").apply(stats, include_groups=False) if not f.empty else pd.DataFrame()
    summary[name] = {"ALL": stats(f), "by_setup": by_setup, "signals": len(s), "not_filled": int((t["exit_reason"] == "not_filled").sum()),
                     "skipped": int((t["exit_reason"] == "skipped_in_trade").sum())}

base = trades_all["RTH only 09:30-15:30"]
by_regime = base.groupby("regime").apply(stats, include_groups=False)
win = pd.cut(base["hour"], [9.5, 11.0, 11.5, 13.5, 15.5], labels=["09:30-11:00", "11:00-11:30", "13:30 (lunch excl.)", "13:30-15:30"], right=False)
by_window = base.groupby(win, observed=True).apply(stats, include_groups=False)
by_side = base.groupby(["setup", "side"]).apply(stats, include_groups=False)

pstats = backtest.pattern_stats(frame, k_atr=1.0, horizon=12)

# ------------------------------------------------------------ challenge math
# A) one-shot: enter at a random RTH 5m close (no edge), bracket stop X / target 3X,
#    must resolve by 16:00. P(target first). Baseline for "what does 3:1 cost".
rng = np.random.default_rng(1)
h, l, c = frame["high"].to_numpy(), frame["low"].to_numpy(), frame["close"].to_numpy()
idx = frame.index
mins = idx.hour * 60 + idx.minute
day = idx.normalize()
rth_pos = np.flatnonzero((mins >= 9 * 60 + 30) & (mins < 15 * 60 + 30))
one_shot = []
for stop in [5, 10, 15, 20, 30, 40]:
    res = {"stop_pts": stop}
    for mult in [3.0]:
        wins = losses = flat = 0
        for _ in range(4000):
            i = rng.choice(rth_pos)
            side = 1 if rng.random() < 0.5 else -1
            e = c[i]
            tgt, stp = e + side * mult * stop, e - side * stop
            outcome = 0
            j = i + 1
            while j < len(c) and day[j] == day[i] and mins[j] < 16 * 60:
                hs = (l[j] <= stp) if side > 0 else (h[j] >= stp)
                ht = (h[j] >= tgt) if side > 0 else (l[j] <= tgt)
                if hs:
                    outcome = -1; break
                if ht:
                    outcome = 1; break
                j += 1
            if outcome > 0: wins += 1
            elif outcome < 0: losses += 1
            else: flat += 1
        res.update(p_target=round(wins / 4000, 3), p_stop=round(losses / 4000, 3), p_unresolved=round(flat / 4000, 3))
    one_shot.append(res)
one_shot = pd.DataFrame(one_shot)

# B) replay each real day's playbook signals in order with a fixed $ risk per trade,
#    stop when +$1,500 (pass) or -$500 (blown) or the day ends. NQ $20/pt, size floored.
def day_replay(f, risk_usd, max_trades=None):
    rows = []
    for d, g in f.sort_values("time").groupby(pd.to_datetime(f["time"]).dt.date):
        pnl, n, status = 0.0, 0, "unresolved"
        for tr in g.itertuples():
            if max_trades and n >= max_trades:
                break
            # MNQ sizing ($2/pt): contracts = floor(risk / (stop*2))
            ctr = int(risk_usd // (tr.risk_pts * 2))
            if ctr < 1:
                continue
            dollar = (tr.result_r * tr.risk_pts - COST_PTS) * 2 * ctr
            pnl += dollar
            n += 1
            if pnl <= -500:
                status = "blown"; break
            if pnl >= 1500:
                status = "passed"; break
        rows.append(dict(day=d, status=status, pnl=round(pnl), trades=n))
    return pd.DataFrame(rows)


all_days = pd.Index(pd.to_datetime(rth.index.date).unique())
chal = []
for label in ["RTH only 09:30-15:30", "RTH, min 3.3R"]:
    f = trades_all[label]
    for risk in [100, 167, 250, 450]:
        r = day_replay(f, risk)
        n_days = len(all_days)
        passed = (r["status"] == "passed").sum()
        blown = (r["status"] == "blown").sum()
        chal.append(dict(signals=label, risk_per_trade=risk, days=n_days, days_with_trade=len(r),
                         pass_pct=round(100 * passed / n_days, 1), blown_pct=round(100 * blown / n_days, 1),
                         neither_pct=round(100 * (n_days - passed - blown) / n_days, 1)))
chal = pd.DataFrame(chal)

# C) multi-day (no one-day limit): run the whole RTH signal stream continuously
#    with fixed risk until +1500 / -500. How often does it pass, from random start days?
def stream(f, risk, start):
    pnl = 0.0
    for tr in f[pd.to_datetime(f["time"]) >= start].sort_values("time").itertuples():
        ctr = int(risk // (tr.risk_pts * 2))
        if ctr < 1:
            continue
        pnl += (tr.result_r * tr.risk_pts - COST_PTS) * 2 * ctr
        if pnl <= -500: return "blown"
        if pnl >= 1500: return "passed"
    return "unresolved"

multi = []
f = trades_all["RTH only 09:30-15:30"]
for risk in [50, 100, 167]:
    res = pd.Series([stream(f, risk, d.tz_localize("America/New_York")) for d in all_days[:-10]]).value_counts(normalize=True).round(3)
    multi.append(dict(risk_per_trade=risk, **res.to_dict()))
multi = pd.DataFrame(multi).fillna(0)

pd.set_option("display.width", 200)
with open("results.txt", "w") as fh:
    def p(*a):
        print(*a, file=fh)
    p("DATA", out)
    p("\nREGIME SHARE (all bars)\n", regime_share.to_string())
    p("\nREGIME SHARE (RTH)\n", regime_rth.to_string())
    for name, sm in summary.items():
        p(f"\n=== {name}: signals {sm['signals']}, not filled {sm['not_filled']}, skipped(in trade) {sm['skipped']}")
        p(sm["ALL"].to_string())
        p(sm["by_setup"].to_string())
    p("\nRTH BY REGIME\n", by_regime.to_string())
    p("\nRTH BY WINDOW\n", by_window.to_string())
    p("\nRTH BY SETUP/SIDE\n", by_side.to_string())
    p("\nPATTERN STATS (5m, +/-1 ATR within 12 bars)\n", pstats.to_string(index=False))
    p("\nONE-SHOT 3:1 RANDOM ENTRY (no edge), by stop size\n", one_shot.to_string(index=False))
    p("\nONE-DAY CHALLENGE REPLAY ($500 loss / $1,500 target, MNQ sizing)\n", chal.to_string(index=False))
    p("\nMULTI-DAY STREAM (no time limit)\n", multi.to_string(index=False))

frame.to_pickle("frame.pkl")
for k, v in trades_all.items():
    v.to_csv(f"trades_{k.split()[0].replace(',', '')}_{len(v)}.csv", index=False)
print(open("results.txt").read())
