"""Journal + MAE/MFE (§6.8).

Fills (user hub) or manual trades (replay) -> trades -> per-trade MAE/MFE from
closed 1m bars, R planned vs realised, and the context at entry (regime, setup,
location, trigger, 30-min window, rule breaks).

MAE/MFE resolution is 1 minute: the entry and exit bars are counted in full, so
heat can be overstated by up to one bar's range. That bias is the same for the
random-entry baseline (also 1m bars), so the comparison stays fair.
"""
from __future__ import annotations

import io
import json
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from pattern_engine import regime as rg

from . import noise as noise_mod
from .config import point_value

ET = "America/New_York"
BASE_PRICE = 27500.0


@dataclass
class Fill:
    ts: pd.Timestamp
    side: str                 # buy | sell
    size: int
    price: float
    fees: float = 0.0
    id: str | None = None


@dataclass
class ManualTrade:
    side: str                 # long | short
    entry_ts: pd.Timestamp
    entry: float
    exit_ts: pd.Timestamp | None
    exit: float | None
    contracts: int = 1
    stop: float | None = None
    target: float | None = None
    setup: str | None = None
    fees: float = 0.0
    note: str = ""
    id: str = field(default_factory=lambda: pd.Timestamp.now().strftime("m%Y%m%d%H%M%S%f"))

    def to_json(self) -> str:
        d = asdict(self)
        for k in ("entry_ts", "exit_ts"):
            d[k] = None if d[k] is None else pd.Timestamp(d[k]).isoformat()
        return json.dumps(d)

    @classmethod
    def from_json(cls, s: str) -> "ManualTrade":
        d = json.loads(s)
        for k in ("entry_ts", "exit_ts"):
            d[k] = None if d[k] is None else pd.Timestamp(d[k])
        return cls(**d)


# ---------------------------------------------------------------- fills -> trades
def fills_from_projectx(raw: list[dict]) -> list[Fill]:
    out = []
    for f in raw:
        if f.get("voided"):
            continue
        ts = f.get("ts") if f.get("ts") is not None else pd.Timestamp(f["creationTimestamp"]).tz_convert(ET)
        out.append(Fill(ts, "buy" if f.get("side") == 0 else "sell", int(f["size"]), float(f["price"]),
                        float(f.get("fees") or 0) + float(f.get("commissions") or 0), str(f.get("id"))))
    return out


def group_fills(fills: list[Fill]) -> list[dict]:
    """Flat -> position -> flat = one trade. A fill that flips the position is split."""
    trades, cur, pos = [], None, 0
    for f in sorted(fills, key=lambda x: x.ts):
        q = f.size if f.side == "buy" else -f.size
        fee_per = f.fees / f.size if f.size else 0.0
        while q != 0:
            if pos == 0:
                cur = {"side": "long" if q > 0 else "short", "entry_ts": f.ts, "in_qty": 0, "in_val": 0.0,
                       "out_qty": 0, "out_val": 0.0, "fees": 0.0, "max_qty": 0, "exit_ts": None, "fills": []}
            same = (q > 0) == (cur["side"] == "long")
            if same:
                take = q
                cur["in_qty"] += abs(take); cur["in_val"] += abs(take) * f.price
            else:
                take = -pos if abs(q) > abs(pos) else q        # close at most the open size
                cur["out_qty"] += abs(take); cur["out_val"] += abs(take) * f.price
            cur["fees"] += abs(take) * fee_per
            cur["fills"].append(f.id)
            pos += take
            q -= take
            cur["max_qty"] = max(cur["max_qty"], abs(pos))
            if pos == 0:
                cur["exit_ts"] = f.ts
                trades.append(_finish(cur))
                cur = None
    if cur is not None:
        trades.append(_finish(cur))
    return trades


def _finish(c: dict) -> dict:
    return {"id": "f" + str(c["fills"][0]), "side": c["side"], "entry_ts": c["entry_ts"],
            "entry": c["in_val"] / c["in_qty"], "exit_ts": c["exit_ts"],
            "exit": c["out_val"] / c["out_qty"] if c["out_qty"] and c["exit_ts"] is not None else None,
            "contracts": c["max_qty"], "fees": c["fees"], "stop": None, "target": None, "setup": None,
            "source": "fills"}


# ---------------------------------------------------------------- per-trade analysis
def mae_mfe(bars: pd.DataFrame, side: str, entry: float, t0: pd.Timestamp, t1: pd.Timestamp) -> tuple[float, float]:
    w = bars[(bars.index >= t0.floor("min")) & (bars.index <= t1.floor("min"))]
    if w.empty:
        return float("nan"), float("nan")
    if side == "long":
        return max(0.0, entry - w["low"].min()), max(0.0, w["high"].max() - entry)
    return max(0.0, w["high"].max() - entry), max(0.0, entry - w["low"].min())


def analyze(t: dict, bars: pd.DataFrame, cfg: dict, state=None, news_df: pd.DataFrame | None = None,
            now: pd.Timestamp | None = None) -> dict:
    pv = point_value(cfg, cfg["account"].get("instrument"))
    sign = 1 if t["side"] == "long" else -1
    open_ = t.get("exit") is None or t.get("exit_ts") is None
    end_ts = now if open_ else t["exit_ts"]
    last = float(bars["close"].iloc[-1]) if open_ and len(bars) else t.get("exit")
    exit_px = last if open_ else t["exit"]
    pnl_pts = (exit_px - t["entry"]) * sign if exit_px is not None else float("nan")
    mae, mfe = mae_mfe(bars, t["side"], t["entry"], t["entry_ts"], end_ts) if end_ts is not None else (np.nan, np.nan)
    stop_pts = (t["entry"] - t["stop"]) * sign if t.get("stop") else None
    tgt_pts = (t["target"] - t["entry"]) * sign if t.get("target") else None
    row = {
        "id": t["id"], "status": "open" if open_ else "closed", "side": t["side"], "contracts": t["contracts"],
        "entry_ts": t["entry_ts"], "entry": t["entry"], "exit_ts": None if open_ else t["exit_ts"],
        "exit": None if open_ else t["exit"],
        "pnl_pts": pnl_pts, "pnl_usd": pnl_pts * pv * t["contracts"] - (t.get("fees") or 0.0),
        "mae_pts": mae, "mfe_pts": mfe,
        "minutes": (end_ts - t["entry_ts"]).total_seconds() / 60 if end_ts is not None else np.nan,
        "stop": t.get("stop"), "target": t.get("target"),
        "r_planned": (tgt_pts / stop_pts) if stop_pts and tgt_pts and stop_pts > 0 else None,
        "r_realized": (pnl_pts / stop_pts) if stop_pts and stop_pts > 0 else None,
        "setup": t.get("setup"), "source": t.get("source", "manual"), "note": t.get("note", ""),
    }
    row.update(context(t, bars, cfg, state, news_df, stop_pts))
    return row


def context(t: dict, bars: pd.DataFrame, cfg: dict, state, news_df, stop_pts) -> dict:
    e_ts, e = t["entry_ts"], t["entry"]
    hm = e_ts.hour + e_ts.minute / 60
    out = {"window": noise_mod.window_key(e_ts), "regime": None, "trigger": None, "location": None,
           "signal": None, "rule_breaks": ""}
    breaks = []
    if 11.5 <= hm < 13.5:
        breaks.append("lunch")
    if 15.5 <= hm < 18:
        breaks.append("after 15:30")
    if news_df is not None and not news_df.empty:
        d = (news_df["ts"] - e_ts).abs()
        if (d <= pd.Timedelta(minutes=5)).any():
            breaks.append("news lockout")
    if t.get("contracts", 0) > int(cfg["account"].get("contracts", 1)):
        breaks.append("oversize")
    hist = bars[bars.index < e_ts.floor("min")]
    if stop_pts is not None and len(hist) >= 32:
        nf = noise_mod.compute(hist.iloc[-300:], cfg)["stop_floor"]
        if stop_pts < nf:
            breaks.append(f"stop inside noise ({stop_pts:.1f} < {nf:.1f})")
    if state is not None:
        f5 = state.frame_5m
        if f5 is not None and len(f5):
            known = f5[f5.index + pd.Timedelta(minutes=5) <= e_ts]
            if len(known):
                out["regime"] = known["regime"].iloc[-1]
        sigs = [s for s in state.signals if s["side"] == t["side"]
                and e_ts - pd.Timedelta(minutes=5) <= s["known_at"] <= e_ts + pd.Timedelta(minutes=1)]
        if sigs:
            s = sigs[-1]
            out["signal"] = f"{s['tf']} {s['setup']}"
            out["trigger"] = s["trigger"]
            out["location"] = s["location"]
            if not t.get("setup"):
                t["setup"] = s["setup"]
        if out["location"] is None and state.noise:
            near = 0.5 * state.noise.get("atr14_1m", 10)
            cands = [l for l in state.levels if l.get("kind") not in ("vwap",) and abs(l["price"] - e) <= near]
            if cands:
                out["location"] = min(cands, key=lambda l: abs(l["price"] - e))["name"]
        setup = t.get("setup")
        if setup and out["regime"] and setup not in rg.ALLOWED_SETUPS.get(out["regime"], set()):
            breaks.append(f"setup {setup} not allowed in {out['regime']}")
    out["rule_breaks"] = ", ".join(breaks)
    return out


def build(trades: list[dict], bars: pd.DataFrame, cfg: dict, state=None, news_df=None,
          now: pd.Timestamp | None = None) -> pd.DataFrame:
    rows = [analyze(dict(t), bars, cfg, state, news_df, now) for t in trades]
    df = pd.DataFrame(rows)
    return df.sort_values("entry_ts").reset_index(drop=True) if len(df) else df


def manual_to_dict(m: ManualTrade) -> dict:
    d = asdict(m)
    d["source"] = "manual"
    return d


# ---------------------------------------------------------------- edge panel
def edge_summary(df: pd.DataFrame, cfg: dict, price: float | None, seed: int = 7) -> dict:
    j = cfg.get("journal", {})
    scale = (price or BASE_PRICE) / BASE_PRICE
    base_med = float(j.get("baseline_mae_median", 14.9)) * scale
    base_p75 = float(j.get("baseline_mae_p75", 35.0)) * scale
    min_n = int(j.get("min_winners", 10))
    closed = df[df["status"] == "closed"] if len(df) else df
    wins = closed[closed["pnl_pts"] > 0]["mae_pts"].dropna().to_numpy() if len(closed) else np.array([])
    out = {"n_trades": int(len(closed)), "n_winners": int(len(wins)), "baseline_median": base_med,
           "baseline_p75": base_p75, "median": None, "p75": None, "ci_hi": None, "verdict": "", "mae": wins}
    if len(wins) == 0:
        out["verdict"] = "No winning trades logged yet."
        return out
    med = float(np.median(wins))
    out["median"], out["p75"] = med, float(np.percentile(wins, 75))
    rng = np.random.default_rng(seed)
    boots = np.median(rng.choice(wins, size=(2000, len(wins)), replace=True), axis=1)
    out["ci_hi"] = float(np.percentile(boots, 90))
    head = f"Your winners' median heat is {med:.1f} pts vs {base_med:.1f} random."
    if len(wins) < min_n:
        out["verdict"] = f"{head} Only {len(wins)} winners; need {min_n}+ to judge."
    elif out["ci_hi"] < base_med:
        out["verdict"] = f"{head} Clearly lower (90% bootstrap upper bound {out['ci_hi']:.1f}): entries show edge."
    else:
        out["verdict"] = (f"{head} Not clearly lower (90% upper bound {out['ci_hi']:.1f}): "
                          f"no measurable entry edge yet.")
    return out


def to_csv(df: pd.DataFrame) -> bytes:
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return buf.getvalue().encode()
