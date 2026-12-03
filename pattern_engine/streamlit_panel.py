"""Drop-in Streamlit panel. In your dashboard:

    from pattern_engine.streamlit_panel import render_panel
    render_panel(bars_df, news_events=todays_release_times)

`bars_df` = 1-5m OHLCV bars (DatetimeIndex, ET or tz-aware) from your
ProjectX/TopStepX feed adapter. Streamlit is imported lazily so the rest of the
package works without it.
"""
from __future__ import annotations

from typing import Iterable

import pandas as pd
import plotly.graph_objects as go

from . import backtest, plotting, signals as sig, status


def render_panel(bars: pd.DataFrame, news_events: Iterable[pd.Timestamp] | None = None,
                 cfg: sig.ScanConfig | None = None, show_chart: bool = True, lookback_bars: int = 300):
    import streamlit as st

    frame = sig.analyze(bars, news_events)
    sigs = sig.scan(frame, cfg)
    card = status.report(frame, sigs)

    st.subheader("Regime / setup status")
    c1, c2, c3 = st.columns(3)
    c1.metric("Regime", frame["regime"].iloc[-1])
    c2.metric("Allowed setups", card["allowed_setups"])
    c3.metric("Status", card["setup_status"])
    st.table(pd.Series(card, name="").to_frame())

    if show_chart:
        view = frame.tail(lookback_bars)
        fig = go.Figure(go.Candlestick(x=view.index, open=view["open"], high=view["high"],
                                       low=view["low"], close=view["close"], name="price"))
        plotting.add_regime_bands(fig, view)
        plotting.add_keltner(fig, view)
        plotting.add_patterns(fig, view)
        plotting.add_signals(fig, sigs[sigs["time"] >= view.index[0]])
        fig.update_layout(height=600, xaxis_rangeslider_visible=False)
        st.plotly_chart(fig, use_container_width=True)

    with st.expander("Signals today"):
        st.dataframe(sigs.tail(20))
    with st.expander("Backtest on loaded data"):
        trades = backtest.simulate(frame, sigs)
        st.dataframe(backtest.summarize(trades))
        st.caption("Candle pattern hit rates on these bars vs the book's numbers:")
        st.dataframe(backtest.pattern_stats(frame))
    return frame, sigs, card
