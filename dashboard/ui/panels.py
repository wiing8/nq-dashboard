"""Streamlit panels. Every number carries a tooltip (HTML title / st help=)."""
from __future__ import annotations

import html

import pandas as pd

STATUS_COLORS = {"NONE": "#9e9e9e", "WATCHING": "#4fc3f7", "ARMED": "#ffb74d", "FIRED": "#00e676",
                 "INVALID": "#ef5350"}
CONN_COLORS = {"green": "#00e676", "amber": "#ffb300", "red": "#ff5252"}

CSS = """
<style>
.block-container {padding-top: 2.6rem; padding-bottom: 0.5rem; max-width: 100%;}
.nq-card {font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px;
          background: #161b26; border: 1px solid #2a3142; border-radius: 6px; padding: 8px 12px;}
.nq-card .row {display: flex; line-height: 1.55;}
.nq-card .k {color: #8a94a6; width: 112px; flex-shrink: 0;}
.nq-card .v {color: #e6e6e6; cursor: help;}
.nq-head {display: flex; gap: 18px; align-items: center; font-size: 14px; margin-bottom: 6px;}
.nq-dot {display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px;}
.nq-badge {background: #6a1b9a; color: #fff; padding: 1px 8px; border-radius: 4px; font-weight: 600;
           font-size: 12px; letter-spacing: .05em;}
.nq-price {font-size: 22px; font-weight: 600; font-family: ui-monospace, Menlo, monospace;}
.nq-muted {color: #8a94a6; font-size: 12px;}
.nq-panel {background: #161b26; border: 1px solid #2a3142; border-radius: 6px; padding: 8px 12px;
           margin-bottom: 8px; font-size: 13px;}
.nq-panel h4 {margin: 0 0 4px 0; font-size: 13px; color: #8a94a6; text-transform: uppercase; letter-spacing: .06em;}
.nq-banner {padding: 6px 10px; border-radius: 4px; font-weight: 600; margin: 4px 0;}
</style>
"""


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def header_html(state, live) -> str:
    st = live.status
    dot = CONN_COLORS.get(st.level, "#9e9e9e")
    parts = [f'<span title="{esc("Feed connection: " + st.message)}"><span class="nq-dot" '
             f'style="background:{dot}"></span>{esc(st.message)}</span>']
    if live.mode == "replay":
        parts.append('<span class="nq-badge" title="Historical replay: data from nq_1m.parquet played through the '
                     'live pipeline (synthetic ticks -> BarBuilder -> Engine)">REPLAY</span>')
    if live.last_price is not None:
        parts.append(f'<span class="nq-price" title="Last trade price (forming bar close)">'
                     f'{live.last_price:,.2f}</span>')
    if live.now is not None:
        parts.append(f'<span class="nq-muted" title="Feed clock (sim time in replay), ET">'
                     f'{live.now.strftime("%a %Y-%m-%d %H:%M:%S")} ET</span>')
    if state.ts is not None:
        parts.append(f'<span class="nq-muted" title="Time of the last CLOSED 1m bar the engine ran on, and '
                     f'how long the engine took for it">last close {state.ts.strftime("%H:%M")} · '
                     f'engine {state.engine_ms:.0f} ms</span>')
    return '<div class="nq-head">' + "".join(parts) + "</div>"


def status_card_html(state) -> str:
    if not state.card:
        return '<div class="nq-card">waiting for the first closed bar…</div>'
    rows = []
    for k, v in state.card.items():
        style = ""
        if k == "Status":
            color = STATUS_COLORS.get(str(v).split()[0], "#e6e6e6")
            style = f' style="color:{color}; font-weight:700"'
        elif k == "Next":
            style = ' style="font-weight:700"'
        tip = state.card_help.get(k, "")
        rows.append(f'<div class="row"><span class="k">{esc(k)}:</span>'
                    f'<span class="v" title="{esc(tip)}"{style}>{esc(v)}</span></div>')
    return '<div class="nq-card">' + "".join(rows) + "</div>"


def panel_html(title: str, rows: list[tuple[str, str, str]], banner: str | None = None,
               banner_color: str = "#b71c1c") -> str:
    """rows = (label, value, tooltip)."""
    body = "".join(f'<div class="row" style="display:flex;justify-content:space-between">'
                   f'<span class="nq-muted">{esc(k)}</span><span title="{esc(t)}" style="cursor:help">{esc(v)}</span></div>'
                   for k, v, t in rows)
    b = (f'<div class="nq-banner" style="background:{banner_color}">{esc(banner)}</div>' if banner else "")
    return f'<div class="nq-panel"><h4>{esc(title)}</h4>{b}{body}</div>'


def regime_panel_html(state) -> str:
    rows = [
        ("5m regime", state.regime_5m or "—", state.regime_5m_why),
        ("1m regime", state.regime_1m or "—", state.regime_1m_why),
        ("Allowed setups", ", ".join(state.allowed_setups) or "none",
         "pattern_engine.regime.ALLOWED_SETUPS[5m regime]: TREND A/B/D, RANGE B/C, TRANSITION B/D, CHOP/NEWS none"),
        ("Signals today", str(len(state.signals)),
         "Setups A–D fired today (since 18:00 ET) on closed 1m and 5m bars"),
    ]
    return panel_html("Regime", rows)


def signals_frame(state) -> pd.DataFrame:
    if not state.signals:
        return pd.DataFrame()
    df = pd.DataFrame(list(state.signals))
    df["time"] = pd.to_datetime(df["time"]).dt.strftime("%H:%M")
    cols = ["time", "tf", "setup", "side", "order", "entry", "stop", "target", "planned_r", "risk_pts",
            "target_level", "regime", "location", "trigger"]
    return df[cols].iloc[::-1].reset_index(drop=True)


LEVEL_COLORS = {"green": "#00c853", "amber": "#ffab00", "red": "#ff1744"}


def checklist_html(res: dict) -> str:
    if res.get("error"):
        return f'<div class="nq-banner" style="background:#b71c1c">{esc(res["error"])}</div>'
    head = (f'<div class="row" style="display:flex;justify-content:space-between;font-weight:600">'
            f'<span title="(stop pts + cost) × $/pt × contracts">risk ${res["risk_usd"]:,.0f}</span>'
            f'<span title="(target pts − cost) × $/pt × contracts">reward ${res["reward_usd"]:,.0f}</span>'
            f'<span title="target pts ÷ stop pts">{res["r"]:.2f}R</span>'
            f'<span title="stop / target distance in points">{res["stop_pts"]:.2f} / {res["tgt_pts"]:.2f} pts</span></div>')
    rows = "".join(
        f'<div class="row" style="display:flex;gap:8px"><span style="color:{LEVEL_COLORS[c["level"]]}">●</span>'
        f'<span style="width:150px;color:#8a94a6">{esc(c["check"])}</span>'
        f'<span title="{esc(c.get("tip", ""))}" style="cursor:help">{esc(c["msg"])}</span></div>'
        for c in res["checks"])
    return f'<div class="nq-panel">{head}{rows}</div>'


def noise_panel_html(n: dict | None) -> str:
    if not n:
        return panel_html("Noise", [("—", "warming up", "")])
    tod = f'{n["tod_ratio"]:.2f}×' if n.get("tod_ratio") is not None else "n/a (outside 09:30–16:00)"
    base = n.get("baseline") or {}
    so = n.get("sweep_overshoot", {})
    rows = [
        ("Stop floor", f'{n["stop_floor"]:.1f} pts', "1.5 × avg_range_20 (mean high−low of last 20 closed 1m bars)"),
        ("Avg 1m range (20)", f'{n["avg_range_20"]:.1f} pts', "mean(high − low), last 20 closed 1m bars"),
        ("ToD ratio", tod, f'avg_range_20 ÷ baseline median 1m range for the {n.get("window") or "—"} window '
                           f'({base.get("median_range", float("nan")):.1f} pts scaled to price)'),
        ("ATR14 1m", f'{n["atr14_1m"]:.1f} pts', "Wilder ATR(14) on closed 1m bars"),
        ("Kase warn / DS1", f'{n["devstop_warn"]:.1f} / {n["devstop_1"]:.1f}',
         "Kase two-bar TR over last 30 bars: mean, mean + 1 sd"),
        ("DS2.2 / DS3.6", f'{n["devstop_2_2"]:.1f} / {n["devstop_3_6"]:.1f}', "mean TR2 + 2.2 sd / + 3.6 sd"),
        ("Sweep overshoot p50/p75/p90", f'{so.get("p50", 0):.1f} / {so.get("p75", 0):.1f} / {so.get("p90", 0):.1f}',
         "5y baseline percentiles × ToD ratio × price/27,500"),
        ("ER10", f'{n["er10"]:.2f}', "Kaufman efficiency ratio, 10 bars: |net change| ÷ Σ|changes|. Low = choppy"),
    ]
    return panel_html("Noise", rows)


def account_panel_html(c: dict) -> str:
    color = "#ff5252" if c["inside_noise"] else "#e6e6e6"
    rows = [
        ("Day P&L", f'${c["pnl"]:,.0f}', "Realized + unrealized (manual entry in replay)"),
        ("Room to liquidation", f'${c["room_usd"]:,.0f}', "max_loss + day P&L (trailing: max_loss − drawdown from peak)"),
        ("Room in points", f'{c["room_pts"]:.1f} pts @ {c["contracts"]} {c["instrument"]}',
         "room $ ÷ ($/pt × contracts). Red when smaller than the stop floor"),
        ("Pass odds (rest of day)", f'{c["pass_odds"]:.0%}',
         f'DP: P(+${c["goal"]:,.0f} before −${c["max_loss"]:,.0f}), {c["stop_pts"]:g}/{c["tgt_pts"]:g} pt bracket, '
         f'cost {c["cost"]} pts, win prob = stop/(stop+target) + edge {c["edge"]:.0%}'),
    ]
    body = panel_html("Account", rows)
    if c["inside_noise"]:
        body = body.replace(f'>{c["room_pts"]:.1f} pts', f' style="color:{color}">{c["room_pts"]:.1f} pts', 1)
    banners = "".join(f'<div class="nq-banner" style="background:#b71c1c">{esc(b)}</div>' for b in c["banners"])
    return body.replace("</h4>", "</h4>" + banners, 1)


def news_html(nw: dict | None) -> str:
    if not nw:
        return ""
    if nw.get("locked"):
        return f'<div class="nq-banner" style="background:#6a1b9a">NEWS LOCKOUT: {esc(nw["current"])}</div>'
    if nw.get("next") is not None:
        s = int(nw["countdown_s"])
        cd = f"{s // 86400}d {s % 86400 // 3600}h" if s >= 86400 else f"{s // 3600}h {s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m {s % 60:02d}s"
        style = "background:#8e24aa" if nw.get("alert_due") else "background:#2a3142"
        return (f'<div class="nq-banner" style="{style}" title="Next high-impact release; lockout ±5 min">'
                f'Next high-impact: {esc(nw["next_name"])} {nw["next"]:%a %H:%M} · in {cd}</div>')
    return ""


def mae_hist(edge: dict):
    import plotly.graph_objects as go
    fig = go.Figure(go.Histogram(x=edge["mae"], nbinsx=15, marker_color="#4fc3f7", name="your winners",
                                 hovertemplate="MAE %{x} pts: %{y} trades<extra></extra>"))
    for x, nm, c in ((edge["baseline_median"], "random median", "#ffb74d"),
                     (edge["baseline_p75"], "random p75", "#ff7043"),
                     (edge["median"], "your median", "#00e676")):
        if x is not None:
            fig.add_vline(x=x, line=dict(color=c, dash="dash"), annotation_text=f"{nm} {x:.1f}",
                          annotation_font=dict(size=10, color=c))
    fig.update_layout(template="plotly_dark", paper_bgcolor="#0e1117", plot_bgcolor="#0e1117", height=230,
                      margin=dict(l=10, r=10, t=20, b=30), xaxis_title="MAE of winning trades (pts)",
                      showlegend=False)
    return fig


SIGNAL_HELP = {
    "time": "Bar start time (ET) of the closed bar that fired",
    "tf": "Timeframe the setup fired on",
    "entry": "Entry price: close of the signal bar (market) or the broken box edge (limit D)",
    "stop": "Structural stop + 2 ticks, widened to ≥ 0.5 ATR",
    "target": "Nearest liquidity level that still pays ≥ 2R",
    "planned_r": "(target − entry) ÷ (entry − stop)",
    "risk_pts": "|entry − stop| in points",
}
JOURNAL_HELP = {
    "contracts": "Max contracts held in the trade",
    "entry": "Average entry price", "exit": "Average exit price",
    "pnl_pts": "(exit − entry) × side", "pnl_usd": "pnl pts × $/pt × contracts − fees",
    "mae_pts": "Max adverse excursion, pts, from 1m bars entry→exit (entry/exit bars counted in full)",
    "mfe_pts": "Max favourable excursion, pts, same bars",
    "minutes": "Time in trade",
    "stop": "Planned stop", "target": "Planned target",
    "r_planned": "target pts ÷ stop pts", "r_realized": "pnl pts ÷ planned stop pts",
    "window": "30-min ET window of the entry", "rule_breaks": "Lunch, after 15:30, news, stop inside noise, "
                                                             "setup not allowed in regime, oversize",
}


def column_config(help_map: dict) -> dict:
    import streamlit as st
    return {k: st.column_config.Column(k, help=v) for k, v in help_map.items()}
