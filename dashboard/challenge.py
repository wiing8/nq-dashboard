"""Prop-account limits: room to liquidation, pass odds, day-over rules (§6.4)."""
from __future__ import annotations

import math
from functools import lru_cache

from .config import point_value


def pass_odds(pnl, max_loss, goal, pv, stop_pts, tgt_pts, cost=0.5, edge=0.0, trades_left=8):
    """P(reach +goal before -max_loss). Liquidation caps the effective stop."""
    @lru_cache(None)
    def f(p, n):
        room = max_loss + p
        if room <= 0: return 0.0
        if p >= goal: return 1.0
        if n == 0:    return 0.0
        s = min(stop_pts, room / pv - cost)
        if s <= 0.25: return 0.0
        pw = min(1.0, s / (s + tgt_pts) + edge)
        win, loss = (tgt_pts - cost) * pv, (s + cost) * pv
        return pw * f(round(p + win, 2), n - 1) + (1 - pw) * f(round(p - loss, 2), n - 1)
    return f(round(pnl, 2), trades_left)


def account_state(cfg: dict, pnl: float = 0.0, peak_pnl: float | None = None, losses: int = 0,
                  stop_floor: float | None = None, edge: float = 0.0,
                  stop_pts: float | None = None, tgt_pts: float | None = None) -> dict:
    a = cfg["account"]
    inst = a.get("instrument", "NQ")
    contracts = int(a.get("contracts", 1))
    pv = point_value(cfg, inst) * contracts
    max_loss, goal = float(a["max_loss_usd"]), float(a["day_target_usd"])
    cost = float(a.get("cost_pts_round_trip", 0.5))
    stop = float(stop_pts or a.get("planned_stop_pts", 10))
    tgt = float(tgt_pts or a.get("planned_target_pts", 20))
    if a.get("trailing"):
        peak = max(0.0, pnl if peak_pnl is None else max(peak_pnl, pnl))
        room = max_loss - (peak - pnl)
    else:
        room = max_loss + pnl
    room = max(0.0, room)
    room_pts = room / pv
    p_eff = room - max_loss                    # pnl that gives this room under a fixed floor
    goal_eff = p_eff + (goal - pnl)
    odds = pass_odds(p_eff, max_loss, goal_eff, pv, stop, tgt, cost, edge, int(a.get("trades_left", 8)))
    planned_risk = (stop + cost) * pv
    banners = []
    if stop_floor is not None and room_pts < stop_floor:
        banners.append(f"Next trade's real stop is {room_pts:.1f} pts. Inside noise (floor {stop_floor:.1f}).")
    day_over = False
    if room < planned_risk:
        day_over = True
        banners.append(f"DAY OVER: room ${room:,.0f} < one planned stop (${planned_risk:,.0f}).")
    if losses >= int(a.get("max_losses_per_day", 2)):
        day_over = True
        banners.append(f"DAY OVER: {losses} losses today (limit {a.get('max_losses_per_day', 2)}).")
    if pnl >= goal:
        banners.append("Target reached. Stop trading.")
    return {
        "pnl": pnl, "room_usd": room, "room_pts": room_pts, "contracts": contracts, "instrument": inst,
        "pv": pv, "pass_odds": odds, "edge": edge, "stop_pts": stop, "tgt_pts": tgt, "cost": cost,
        "max_loss": max_loss, "goal": goal, "inside_noise": stop_floor is not None and room_pts < stop_floor,
        "day_over": day_over, "banners": banners, "losses": losses,
    }


def size_fit(per_trade_stop_usd: float, stop_pts: float, cost: float, pv_per_contract: float) -> int:
    return max(0, math.floor(per_trade_stop_usd / ((stop_pts + cost) * pv_per_contract)))
