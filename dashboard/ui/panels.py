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
