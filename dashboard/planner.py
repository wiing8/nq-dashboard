"""Trade planner (§6.5): risk/reward at the configured size plus a green /
amber / red checklist. Advisory only; nothing here sends orders."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from pattern_engine import regime as rg

from .challenge import pass_odds, size_fit
from .config import point_value

GREEN, AMBER, RED = "green", "amber", "red"
RULES = {
    "Regime allows setup": "ALLOWED_SETUPS[5m regime]: TREND A/B/D, RANGE B/C, TRANSITION B/D, CHOP/NEWS_LOCK none",
    "Time window": "Red in lunch 11:30–13:30 ET, after 15:30 ET, or inside a ±5 min high-impact news lockout",
    "Stop outside noise": "stop pts ≥ stop_floor (1.5 × mean 1m range of the last 20 closed bars)",
    "Stop beyond structure": "The level/zone nearest the stop between entry and stop must be ≥ 2 ticks inside the stop; "
                             "amber if it is an unswept level within the p75 sweep overshoot",
    "R": "target pts ÷ stop pts; need ≥ 2.0 (≥ 3.3 in one-shot mode)",
    "Room to target": "Red if an unswept opposing level (or FVG) sits between entry and target; the first one is named",
    "Account survives": "(stop pts + cost) × $/pt × contracts ≤ room to liquidation",
    "Size fits": "floor(per_trade_stop_usd ÷ ((stop pts + cost) × $/pt)); amber if below the configured size",
    "Pass odds": "No-edge DP (+ assumed edge): P(day target before liquidation) now, after a win, after a loss",
    "Chase check": "Limit-on-retest only: red if price is already > 0.5R past the entry",
}
TICK = 0.25


@dataclass
class Plan:
    side: str                 # long | short
    entry: float
    stop: float
    target: float
    setup: str | None = None  # A-D, if from a signal
    order: str = "market"     # market | limit (limit-on-retest -> chase check)
    one_shot: bool = False


@dataclass
class Context:
    now: pd.Timestamp
    price: float
    regime: str | None
    levels: list = field(default_factory=list)
    stop_floor: float | None = None
    sweep_p75: float | None = None
    news_locked: bool = False
    pnl: float = 0.0
    room_usd: float = 500.0
    edge: float = 0.0


def _hm(s: str) -> float:
    h, m = map(int, s.split(":"))
    return h + m / 60


def _structure(levels, side_kind: str):
    """Price-like levels usable as structure; side_kind 'high' or 'low' or None for any."""
    out = []
    for lv in levels:
        if lv.get("kind") in ("vwap", "band"):
            continue
        if lv.get("kind") == "fvg":
            out.append((lv["lo"], lv, "fvg_lo")); out.append((lv["hi"], lv, "fvg_hi"))
        else:
            out.append((lv["price"], lv, "level"))
    return out


def _name(lv, price):
    return f"{lv['name']} {price:,.2f}"


def evaluate(plan: Plan, ctx: Context, cfg: dict) -> dict:
    a, pc = cfg["account"], cfg.get("planner", {})
    long = plan.side == "long"
    sgn = 1 if long else -1
    stop_pts = (plan.entry - plan.stop) * sgn
    tgt_pts = (plan.target - plan.entry) * sgn
    if stop_pts <= 0 or tgt_pts <= 0:
        return {"error": "stop must be beyond entry on the risk side and target on the reward side", "checks": []}
    pv1 = point_value(cfg, a.get("instrument"))
    n = int(a.get("contracts", 1))
    cost = float(a.get("cost_pts_round_trip", 0.5))
    risk_usd = (stop_pts + cost) * pv1 * n
    reward_usd = (tgt_pts - cost) * pv1 * n
    r = tgt_pts / stop_pts
    checks = []

    def add(name, level, msg, tip=""):
        checks.append({"check": name, "level": level, "msg": msg,
                       "tip": (tip + " · " if tip else "") + RULES.get(name, "")})

    # 1 regime
    allowed = rg.ALLOWED_SETUPS.get(ctx.regime, set()) if ctx.regime else set()
    if plan.setup:
        add("Regime allows setup", GREEN if plan.setup in allowed else RED,
            f"{ctx.regime}: allows {', '.join(sorted(allowed)) or 'nothing'}; setup {plan.setup}",
            "ALLOWED_SETUPS[5m regime]")
    else:
        add("Regime allows setup", AMBER if allowed else RED,
            f"{ctx.regime}: allows {', '.join(sorted(allowed)) or 'nothing'} (no setup tagged)", "ALLOWED_SETUPS[5m regime]")

    # 2 time window
    t = ctx.now.hour + ctx.now.minute / 60
    l0, l1 = (_hm(x) for x in pc.get("lunch", ["11:30", "13:30"]))
    last = _hm(pc.get("last_entry", "15:30"))
    if ctx.news_locked:
        add("Time window", RED, "news lockout")
    elif l0 <= t < l1:
        add("Time window", RED, "lunch 11:30–13:30 ET")
    elif t >= last and t < 18:
        add("Time window", RED, "after 15:30 ET")
    elif t < 9.5 or t >= 18:
        add("Time window", AMBER, "outside RTH")
    else:
        add("Time window", GREEN, f"{ctx.now:%H:%M} ET ok")

    # 3 stop outside noise
    if ctx.stop_floor is None:
        add("Stop outside noise", AMBER, "no noise data yet")
    elif stop_pts >= ctx.stop_floor:
        add("Stop outside noise", GREEN, f"{stop_pts:.2f} ≥ floor {ctx.stop_floor:.1f} pts")
    else:
        add("Stop outside noise", RED, f"inside noise: {stop_pts:.2f} < floor {ctx.stop_floor:.1f} pts",
            "stop_floor = 1.5 × mean 1m range (20 bars)")

    # 4 stop beyond structure: structure between stop and entry, nearest to the stop
    between = [(p, lv, k) for p, lv, k in _structure(ctx.levels, None)
               if (plan.stop < p < plan.entry if long else plan.entry < p < plan.stop)]
    if not between:
        add("Stop beyond structure", AMBER, "no level/zone between entry and stop")
    else:
        p, lv, k = min(between, key=lambda x: abs(x[0] - plan.stop))
        gap = abs(p - plan.stop)
        if gap < 2 * TICK:
            add("Stop beyond structure", RED, f"only {gap:.2f} past {_name(lv, p)}; need 2 ticks")
        elif lv.get("kind") != "fvg" and not lv.get("swept", False) and ctx.sweep_p75 and gap < ctx.sweep_p75:
            add("Stop beyond structure", AMBER,
                f"beyond unswept {_name(lv, p)} by {gap:.2f}: within p75 sweep overshoot (≈{ctx.sweep_p75:.1f} pts)",
                "p75 overshoot of a swept 15-bar high/low, scaled by ToD ratio and price")
        else:
            add("Stop beyond structure", GREEN, f"{gap:.2f} pts past {_name(lv, p)}")

    # 5 R
    need = float(pc.get("min_r_one_shot", 3.3) if plan.one_shot else pc.get("min_r", 2.0))
    add("R", GREEN if r >= need else RED, f"{r:.2f}R (need ≥ {need:g})")

    # 6 room to target: first unswept opposing level between entry and target
    opp = [(p, lv) for p, lv, k in _structure(ctx.levels, None)
           if (plan.entry < p < plan.target if long else plan.target < p < plan.entry)
           and not lv.get("swept", False)
           and (lv.get("side") == ("high" if long else "low") or lv.get("kind") == "fvg")]
    if opp:
        p, lv = min(opp, key=lambda x: abs(x[0] - plan.entry))
        add("Room to target", RED, f"{_name(lv, p)} in the way")
    else:
        add("Room to target", GREEN, "no unswept opposing level before target")

    # 7 account survives
    add("Account survives", GREEN if risk_usd <= ctx.room_usd else RED,
        f"risk ${risk_usd:,.0f} vs room ${ctx.room_usd:,.0f}")

    # 8 size fits
    fit = size_fit(float(a.get("per_trade_stop_usd", 250)), stop_pts, cost, pv1)
    add("Size fits", GREEN if fit >= n else (AMBER if fit > 0 else RED),
        f"${a.get('per_trade_stop_usd', 250)} risk fits {fit} contract(s); configured {n}")

    # 9 pass odds now / after win / after loss
    ml, goal = float(a["max_loss_usd"]), float(a["day_target_usd"])
    pvn = pv1 * n
    tl = int(a.get("trades_left", 8))
    p_room = ctx.room_usd - ml
    kw = dict(cost=cost, edge=ctx.edge)
    now = pass_odds(p_room, ml, goal - ctx.pnl + p_room, pvn, stop_pts, tgt_pts, trades_left=tl, **kw)
    win = pass_odds(p_room + reward_usd, ml, goal - ctx.pnl + p_room, pvn, stop_pts, tgt_pts, trades_left=tl - 1, **kw)
    loss = pass_odds(p_room - risk_usd, ml, goal - ctx.pnl + p_room, pvn, stop_pts, tgt_pts, trades_left=tl - 1, **kw)
    add("Pass odds", GREEN if now > 0 else RED, f"now {now:.0%} · if win {win:.0%} · if loss {loss:.0%}",
        "DP: P(+target before liquidation), win prob = stop/(stop+target) + edge")

    # 10 chase check
    if plan.order == "limit":
        past = (ctx.price - plan.entry) * sgn
        if past > float(pc.get("chase_r", 0.5)) * stop_pts:
            add("Chase check", RED, f"missed: don't chase (price {past:.2f} pts past entry = {past / stop_pts:.2f}R)")
        else:
            add("Chase check", GREEN, "price still near entry")
    else:
        add("Chase check", GREEN, "market order")

    worst = RED if any(c["level"] == RED for c in checks) else AMBER if any(c["level"] == AMBER for c in checks) else GREEN
    return {"stop_pts": stop_pts, "tgt_pts": tgt_pts, "r": r, "risk_usd": risk_usd, "reward_usd": reward_usd,
            "contracts": n, "fit": fit, "odds_now": now, "odds_win": win, "odds_loss": loss,
            "checks": checks, "overall": worst}
