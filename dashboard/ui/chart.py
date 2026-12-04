"""Plotly chart: 1m (or 5m) candles + forming bar, EMA 8/21, 5m Keltner,
levels, FVG boxes, regime shading, signal stars. Phase-2 overlays (VWAP bands,
noise band, news shading) hook in through `overlays`."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go


from ..engine import resample_5m

BG = "#0e1117"
GRID = "rgba(255,255,255,0.06)"
UP, DN = "#26a69a", "#ef5350"
LEVEL_COLORS = {"high": "#ef9a9a", "low": "#a5d6a7"}
REGIME_SHADE = {"TREND_UP": "rgba(38,166,91,0.10)", "TREND_DOWN": "rgba(214,69,65,0.10)",
                "RANGE": "rgba(52,120,246,0.07)", "TRANSITION": "rgba(240,180,40,0.05)",
                "CHOP": "rgba(160,160,160,0.12)", "NEWS_LOCK": "rgba(150,60,200,0.18)"}
KEY_LEVEL_COLORS = {"pdh": "#ff5252", "pdl": "#00e676", "asia_high": "#ffb74d", "asia_low": "#ffb74d",
                    "london_high": "#64b5f6", "london_low": "#64b5f6"}


def _naive(idx) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(idx)
    return idx.tz_convert("America/New_York").tz_localize(None) if idx.tz is not None else idx


def _ts(t) -> pd.Timestamp:
    t = pd.Timestamp(t)
    return t.tz_convert("America/New_York").tz_localize(None) if t.tz is not None else t


def _gaps(idx: pd.DatetimeIndex, step: pd.Timedelta) -> list[dict]:
    """Rangebreaks for gaps in the data (maintenance hour, weekends, holes)."""
    if len(idx) < 2:
        return []
    d = idx[1:] - idx[:-1]
    out = []
    for i in (d > step * 3).nonzero()[0]:
        out.append(dict(bounds=[str(idx[i] + step), str(idx[i + 1])]))
    return out


def forming_5m(state, live) -> dict | None:
    """Forming 5m candle from closed 1m bars after the last closed 5m bucket + the forming 1m bar."""
    f1 = state.frame_1m
    if f1 is None or state.frame_5m is None or not len(state.frame_5m):
        return None
    start = state.frame_5m.index[-1] + pd.Timedelta(minutes=5)
    part = f1[f1.index >= start][["open", "high", "low", "close"]]
    rows = [r for r in part.itertuples()]
    o = part["open"].iloc[0] if len(part) else None
    h = part["high"].max() if len(part) else None
    l = part["low"].min() if len(part) else None
    c = part["close"].iloc[-1] if len(part) else None
    fb = live.forming if live is not None else None
    if fb is not None and fb.ts >= start:
        o = fb.open if o is None else o
        h = fb.high if h is None else max(h, fb.high)
        l = fb.low if l is None else min(l, fb.low)
        c = fb.close
    if o is None:
        return None
    return dict(ts=start, open=o, high=h, low=l, close=c)


def level_priority(lv: dict) -> int:
    """0 = prior day / sessions, 1 = opens / ranges, 2 = equal highs/lows, 3 = swings."""
    k = lv.get("kind")
    return 0 if k == "session" else 1 if k in ("open", "range") else 2 if k == "liquidity" else 3


def build_chart(state, live=None, tf: str = "1m", n_bars: int = 240, height: int = 620,
                overlays: list | None = None, show_regime: bool = True, max_priority: int = 3) -> go.Figure:
    fig = go.Figure()
    if state is None or state.frame_1m is None:
        fig.update_layout(template="plotly_dark", paper_bgcolor=BG, plot_bgcolor=BG, height=height)
        return fig
    step = pd.Timedelta(minutes=5 if tf == "5m" else 1)
    src = state.frame_5m if tf == "5m" and state.frame_5m is not None else state.frame_1m
    view = src.tail(n_bars)
    x = _naive(view.index)

    fig.add_trace(go.Candlestick(
        x=x, open=view["open"], high=view["high"], low=view["low"], close=view["close"], name=f"{tf} closed",
        increasing=dict(line=dict(color=UP), fillcolor=UP), decreasing=dict(line=dict(color=DN), fillcolor=DN),
        showlegend=False))

    # forming bar (drawn only; never fed to the engine)
    fb = None
    if tf == "5m":
        fb = forming_5m(state, live)
    elif live is not None and live.forming is not None and live.forming.ts > state.ts:
        b = live.forming
        fb = dict(ts=b.ts, open=b.open, high=b.high, low=b.low, close=b.close)
    if fb:
        fig.add_trace(go.Candlestick(
            x=[_ts(fb["ts"])], open=[fb["open"]], high=[fb["high"]], low=[fb["low"]], close=[fb["close"]],
            name="forming", showlegend=False, opacity=0.55,
            increasing=dict(line=dict(color="#b0bec5"), fillcolor="rgba(176,190,197,0.3)"),
            decreasing=dict(line=dict(color="#b0bec5"), fillcolor="rgba(176,190,197,0.3)")))

    # EMAs
    for col, color in (("ema8", "#ffd54f"), ("ema21", "#ba68c8")):
        fig.add_trace(go.Scatter(x=x, y=view[col], mode="lines", name=col.upper(),
                                 line=dict(width=1.2, color=color), hoverinfo="skip"))

    # Keltner from 5m, plotted at the time each 5m value became known
    if state.frame_5m is not None and len(state.frame_5m):
        k5 = state.frame_5m[["kc_upper", "kc_mid", "kc_lower"]].copy()
        if tf == "1m":
            k5.index = k5.index + pd.Timedelta(minutes=4)   # last 1m bar of each bucket
            k5 = k5.reindex(view.index.union(k5.index)).ffill().reindex(view.index)
        else:
            k5 = k5.reindex(view.index)
        for col, dash in (("kc_upper", "dot"), ("kc_mid", "dash"), ("kc_lower", "dot")):
            fig.add_trace(go.Scatter(x=x, y=k5[col], mode="lines", name=f"5m {col}", line_shape="hv",
                                     line=dict(width=1, dash=dash, color="rgba(100,181,246,0.55)"),
                                     hoverinfo="skip"))

    x0, x1 = x[0], x[-1] + step * 12
    lo_y, hi_y = float(view["low"].min()), float(view["high"].max())
    pad = (hi_y - lo_y) * 0.25 + 1

    # regime shading (5m regime, primary), drawn from the time each 5m value became known
    if show_regime and state.frame_5m is not None and len(state.frame_5m):
        reg = state.frame_5m["regime"].copy()
        reg.index = reg.index + pd.Timedelta(minutes=5)
        reg = pd.concat([reg[reg.index <= view.index[0]].tail(1), reg[reg.index > view.index[0]]])
        blk = (reg != reg.shift()).cumsum()
        starts = [g.index[0] for _, g in reg.groupby(blk)] + [None]
        for (_, g), nxt in zip(reg.groupby(blk), starts[1:]):
            c = REGIME_SHADE.get(g.iloc[0])
            s0 = max(_ts(g.index[0]), x0)
            e0 = _ts(nxt) if nxt is not None else x1
            if c and e0 > s0:
                fig.add_vrect(x0=s0, x1=e0, fillcolor=c, line_width=0, layer="below")

    # levels: priority order, swept minor levels hidden, overlapping labels merged
    tol = max((hi_y - lo_y + 2 * pad) * 0.022, 0.5)
    for lv in state.levels:
        if lv.get("kind") != "fvg" or (tf == "5m" and lv.get("tf") == "1m"):
            continue
        born = max(_ts(lv.get("born_at", view.index[0])), x0)
        color = "rgba(38,166,154,0.16)" if lv["side"] == "low" else "rgba(239,83,80,0.16)"
        fig.add_shape(type="rect", x0=born, x1=x1, y0=lv["lo"], y1=lv["hi"], fillcolor=color,
                      line=dict(width=0), layer="below")
        fig.add_annotation(x=born, y=lv["hi"], text=lv["name"], showarrow=False, xanchor="left",
                           yanchor="bottom", font=dict(size=9, color="#9e9e9e"))
    lines = []
    for lv in state.levels:
        if lv.get("kind") in ("fvg", "vwap", "band"):
            continue
        prio = level_priority(lv)
        if prio > max_priority or (lv.get("swept") and prio >= 2):
            continue
        if not (lo_y - pad <= lv["price"] <= hi_y + pad):
            continue
        lines.append((prio, lv))
    labels: list[list] = []                       # [y, text parts, color]
    for prio, lv in sorted(lines, key=lambda t: t[0]):
        p = lv["price"]
        color = KEY_LEVEL_COLORS.get(lv.get("key"), LEVEL_COLORS.get(lv.get("side"), "#bdbdbd"))
        swept = bool(lv.get("swept"))
        width = 1.4 if prio == 0 else 1.0 if prio <= 2 else 0.7
        lx0 = max(_ts(lv["born_at"]), x0) if lv.get("born_at") is not None else x0
        fig.add_shape(type="line", x0=lx0, x1=x1, y0=p, y1=p, opacity=0.55 if swept else 1.0,
                      line=dict(color=color, width=width, dash="dash" if swept else "solid"))
        text = f"{lv['name']}{' ✓' if swept else ''}"
        hit = next((l for l in labels if abs(l[0] - p) < tol), None)
        if hit:
            hit[1].append(text)
        else:
            labels.append([p, [text], color, p])
    for y, parts, color, p in labels:
        more = f" +{len(parts) - 2}" if len(parts) > 2 else ""
        fig.add_annotation(x=x1, y=y, text=f"{' · '.join(parts[:2])}{more} {p:,.2f}", showarrow=False,
                           xanchor="right", yanchor="bottom", font=dict(size=10, color=color),
                           hovertext="<br>".join(parts), bgcolor="rgba(14,17,23,0.6)")

    for ov in overlays or []:
        ov(fig, state, view, x, tf)

    # signals in view
    if state.signals:
        for s in state.signals:
            t = pd.Timestamp(s["time"])
            if tf == "1m" and s["tf"] == "5m":
                t = t + pd.Timedelta(minutes=4)
            if tf == "5m" and s["tf"] == "1m":
                continue
            if t < view.index[0]:
                continue
            color = UP if s["side"] == "long" else DN
            fig.add_trace(go.Scatter(
                x=[_ts(t)], y=[s["entry"]], mode="markers+text", text=[f"{s['setup']}·{s['tf']}"],
                textposition="middle left", textfont=dict(size=9, color=color),
                marker=dict(symbol="star", size=13 if s["tf"] == "5m" else 10, color=color,
                            line=dict(width=1, color="#ffffff")), showlegend=False,
                hovertext=(f"{s['tf']} {s['setup']} {s['side']} {s['order']} @ {s['entry']:,.2f}<br>"
                           f"stop {s['stop']:,.2f} · target {s['target']:,.2f} ({s['planned_r']}R)<br>"
                           f"{s['location']} · {s['trigger']} · {s['regime']}"),
                hoverinfo="text"))

    # last price line
    if live is not None and live.last_price is not None:
        fig.add_hline(y=live.last_price, line=dict(color="#90caf9", width=0.8, dash="dot"),
                      annotation_text=f"{live.last_price:,.2f}", annotation_position="top left",
                      annotation_font=dict(color="#90caf9", size=11))

    fig.update_layout(
        template="plotly_dark", paper_bgcolor=BG, plot_bgcolor=BG, height=height,
        margin=dict(l=10, r=70, t=10, b=10), xaxis_rangeslider_visible=False, showlegend=True,
        legend=dict(orientation="h", y=1.02, x=0, font=dict(size=10), bgcolor="rgba(0,0,0,0)"),
        hovermode="x unified", uirevision=tf,
        yaxis=dict(side="right", gridcolor=GRID, range=[lo_y - pad * 0.4, hi_y + pad * 0.4], tickformat=",.2f"),
        xaxis=dict(gridcolor=GRID, range=[x0, x1], rangebreaks=_gaps(view.index.union(
            pd.DatetimeIndex([fb["ts"]]) if fb else view.index[:0]).tz_convert("America/New_York").tz_localize(None), step)),
    )
    return fig


# ------------------------------------------------------------------ phase-2 overlays
def overlay_vwap(fig, state, view, x, tf):
    vw = state.vwap
    if vw is None or tf != "1m":
        return
    v = vw.reindex(view.index)
    for pre, color, nm in (("s_", "#80cbc4", "Session VWAP"), ("r_", "#f48fb1", "RTH VWAP")):
        if f"{pre}vwap" not in v:
            continue
        fig.add_trace(go.Scatter(x=x, y=v[f"{pre}vwap"], mode="lines", name=nm, line=dict(width=1.4, color=color),
                                 hovertemplate=nm + " %{y:,.2f}<extra></extra>"))
        for b in ("up1", "dn1", "up2", "dn2"):
            fig.add_trace(go.Scatter(x=x, y=v[f"{pre}{b}"], mode="lines", showlegend=False, hoverinfo="skip",
                                     line=dict(width=0.6, color=color, dash="dot" if b.endswith("2") else "dash")))


def make_noise_overlay(entry: float | None = None, side: str | None = None):
    """Band entry ± stop_floor plus DevStop lines on the risk side (or around last price)."""
    def ov(fig, state, view, x, tf):
        n = state.noise
        if not n:
            return
        ref = entry if entry is not None else state.last_price
        x0 = x[-1] - pd.Timedelta(minutes=(30 if tf == "1m" else 150))
        x1 = x[-1] + pd.Timedelta(minutes=(12 if tf == "1m" else 60))
        fig.add_shape(type="rect", x0=x0, x1=x1, y0=ref - n["stop_floor"], y1=ref + n["stop_floor"],
                      fillcolor="rgba(255,235,59,0.07)", line=dict(width=0.5, color="rgba(255,235,59,0.35)"))
        sides = [-1] if side == "long" else [1] if side == "short" else [-1, 1]
        for k, nm in (("devstop_1", "DS1"), ("devstop_2_2", "DS2.2")):
            for s in sides:
                y = ref + s * n[k]
                fig.add_shape(type="line", x0=x0, x1=x1, y0=y, y1=y, line=dict(width=0.8, color="#fff176", dash="dot"))
                fig.add_annotation(x=x0, y=y, text=nm, showarrow=False, xanchor="left", yanchor="bottom",
                                   font=dict(size=9, color="#fff176"))
    return ov


def make_news_overlay(events: pd.DataFrame | None, before=5, after=5):
    def ov(fig, state, view, x, tf):
        if events is None or events.empty:
            return
        t0, t1 = view.index[0], view.index[-1] + pd.Timedelta(minutes=30)
        for r in events[(events["ts"] >= t0 - pd.Timedelta(minutes=after)) & (events["ts"] <= t1)].itertuples():
            fig.add_vrect(x0=_ts(r.ts - pd.Timedelta(minutes=before)), x1=_ts(r.ts + pd.Timedelta(minutes=after)),
                          fillcolor="rgba(156,39,176,0.22)", line_width=0, layer="below",
                          annotation_text=r.name, annotation_position="top left",
                          annotation_font=dict(size=9, color="#ce93d8"))
    return ov
