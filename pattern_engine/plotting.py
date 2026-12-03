"""Plotly overlays for the Streamlit/Plotly dashboard. Each helper draws onto
an existing go.Figure so it can sit on top of your current candle chart."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from .candles import PATTERNS

REGIME_COLORS = {
    "TREND_UP": "rgba(38,166,91,0.08)",
    "TREND_DOWN": "rgba(214,69,65,0.08)",
    "RANGE": "rgba(52,120,246,0.06)",
    "TRANSITION": "rgba(240,180,40,0.06)",
    "CHOP": "rgba(120,120,120,0.12)",
    "NEWS_LOCK": "rgba(150,60,200,0.12)",
}


def add_keltner(fig: go.Figure, frame: pd.DataFrame, row: int | None = None, col: int | None = None):
    kw = dict(row=row, col=col) if row else {}
    for c, dash in (("kc_upper", "dot"), ("kc_mid", "solid"), ("kc_lower", "dot")):
        fig.add_trace(go.Scatter(x=frame.index, y=frame[c], name=c, mode="lines",
                                 line=dict(width=1, dash=dash)), **kw)
    return fig


def add_regime_bands(fig: go.Figure, frame: pd.DataFrame, max_bands: int = 400):
    """Shade contiguous regime blocks. Capped to keep the figure light."""
    reg = frame["regime"].fillna("NA")
    block = (reg != reg.shift()).cumsum()
    spans = frame.assign(_b=block, _r=reg).groupby("_b").agg(start=("_r", lambda s: s.index[0]),
                                                              end=("_r", lambda s: s.index[-1]),
                                                              regime=("_r", "first"))
    for s in spans.tail(max_bands).itertuples():
        color = REGIME_COLORS.get(s.regime)
        if color:
            fig.add_vrect(x0=s.start, x1=s.end, fillcolor=color, line_width=0, layer="below")
    return fig


def add_patterns(fig: go.Figure, frame: pd.DataFrame, roles=("trigger",),
                 row: int | None = None, col: int | None = None):
    kw = dict(row=row, col=col) if row else {}
    for name, meta in PATTERNS.items():
        if meta.role not in roles or meta.direction == 0:
            continue
        m = frame[f"pat_{name}"]
        if not m.any():
            continue
        sub = frame[m]
        y = sub["low"] * 0.9995 if meta.direction > 0 else sub["high"] * 1.0005
        fig.add_trace(go.Scatter(
            x=sub.index, y=y, mode="markers", name=name,
            marker=dict(symbol="triangle-up" if meta.direction > 0 else "triangle-down", size=8,
                        color="#26a65b" if meta.direction > 0 else "#d64541"),
            hovertext=[f"{name} (book {meta.hit_rate:.0%})" if meta.hit_rate else name] * len(sub),
            hoverinfo="text+x"), **kw)
    return fig


def add_signals(fig: go.Figure, signals: pd.DataFrame, row: int | None = None, col: int | None = None):
    kw = dict(row=row, col=col) if row else {}
    for s in signals.itertuples():
        color = "#26a65b" if s.side == "long" else "#d64541"
        fig.add_trace(go.Scatter(
            x=[s.time], y=[s.entry], mode="markers+text", text=[s.setup], textposition="middle right",
            marker=dict(symbol="star", size=13, color=color), showlegend=False,
            hovertext=f"{s.setup} {s.side} {s.order} @ {s.entry}<br>stop {s.stop} / tgt {s.target} ({s.planned_r}R)"
                      f"<br>{s.location} | {s.trigger} | {s.regime}",
            hoverinfo="text"), **kw)
    return fig
