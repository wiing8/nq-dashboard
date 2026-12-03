"""NQ Live Dashboard: Streamlit entry point. Read-only; never places orders.

Replay:
    streamlit run app.py -- --replay data/nq_1m.parquet --date 2025-10-15 --speed 30
    python app.py --replay data/nq_1m.parquet --date 2025-10-15 --speed 30   (same thing)
Live (phase 3):
    streamlit run app.py -- --live
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="NQ live dashboard")
    p.add_argument("--replay", metavar="PATH", help="1m bars (parquet/CSV) to replay")
    p.add_argument("--date", help="trading day to replay (YYYY-MM-DD, the day the session ends)")
    p.add_argument("--speed", type=float, default=None, help="replay speed, 1-60x")
    p.add_argument("--start", default=None, help="replay start time ET, e.g. 09:00 (earlier bars are backfilled)")
    p.add_argument("--live", action="store_true", help="connect to ProjectX")
    p.add_argument("--config", default=None)
    args, _ = p.parse_known_args(argv)
    return args


def _launched_by_streamlit() -> bool:
    try:
        from streamlit.runtime import exists
        return exists()
    except Exception:
        return False


if __name__ == "__main__" and not _launched_by_streamlit():
    # `python app.py --replay ...` -> re-launch under streamlit, passing the args through.
    os.execvp(sys.executable, [sys.executable, "-m", "streamlit", "run", os.path.abspath(__file__), "--",
                               *sys.argv[1:]])

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from dashboard.config import load_config, resolve  # noqa: E402
from dashboard.ui import chart as chart_mod  # noqa: E402
from dashboard.ui import panels  # noqa: E402

ARGS = parse_args(sys.argv[1:])
st.set_page_config(page_title="NQ Live Dashboard", layout="wide", initial_sidebar_state="collapsed")
st.markdown(panels.CSS, unsafe_allow_html=True)


@st.cache_resource(show_spinner="Loading feed and backfilling history…")
def get_runner(mode: str, path: str | None, date: str | None, speed: float, start: str | None,
               config: str | None):
    from dashboard.runner import Runner
    cfg = load_config(config)
    if mode == "replay":
        from dashboard.feeds import ReplayFeed
        feed = ReplayFeed(resolve(path), date, speed=speed, start=start,
                          grace_s=float(cfg.get("bars", {}).get("close_grace_s", 2.0)))
        runner = Runner(cfg, feed, db_path=":memory:")
    else:
        from dashboard.feeds.projectx_feed import ProjectXFeed  # phase 3
        feed = ProjectXFeed(cfg)
        runner = Runner(cfg, feed)
    return runner.start()


cfg = load_config(ARGS.config)
if ARGS.live:
    mode, path, date = "live", None, None
else:
    mode = "replay"
    path = ARGS.replay or cfg.get("replay", {}).get("path", "data/nq_1m.parquet")
    date = ARGS.date
    if not date:
        st.error("Replay needs a date: `streamlit run app.py -- --replay data/nq_1m.parquet --date 2025-10-15`")
        st.stop()
speed = ARGS.speed or float(cfg.get("replay", {}).get("speed", 30))
runner = get_runner(mode, path, date, speed, ARGS.start, ARGS.config)

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Controls")
    tf = st.radio("Chart timeframe", ["1m", "5m"], horizontal=True, key="tf",
                  help="1m = closed 1m bars + forming bar. 5m = closed 1m bars resampled to 5m.")
    n_bars = st.slider("Bars on chart", 60, 600, 180 if tf == "1m" else 120, step=20, key="n_bars")
    if mode == "replay":
        new_speed = st.slider("Replay speed (×)", 1, 60, int(runner.feed.speed), key="speed")
        runner.feed.speed = float(new_speed)
        c1, c2 = st.columns(2)
        if c1.button("Pause" if not runner.feed.paused else "Resume", width="stretch"):
            runner.feed.paused = not runner.feed.paused
        if c2.button("Restart", width="stretch"):
            runner.stop()
            get_runner.clear()
            st.rerun()


# ------------------------------------------------------------------ layout
left, right = st.columns([2.35, 1], gap="small")


@st.fragment(run_every=1.0)
def main_panel():
    state, live = runner.snapshot()
    st.markdown(panels.header_html(state, live), unsafe_allow_html=True)
    if live.error:
        st.error("Runner error"); st.code(live.error)
    st.markdown(panels.status_card_html(state), unsafe_allow_html=True)
    fig = chart_mod.build_chart(state, live, tf=st.session_state.get("tf", "1m"),
                                n_bars=st.session_state.get("n_bars", 180))
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key="chart")


@st.fragment(run_every=2.0)
def side_panel():
    state, live = runner.snapshot()
    st.markdown(panels.regime_panel_html(state), unsafe_allow_html=True)
    st.markdown(panels.panel_html("Account", [("—", "phase 2", "challenge.py: room to liquidation, pass odds")]),
                unsafe_allow_html=True)
    st.markdown(panels.panel_html("Trade planner", [("—", "phase 2", "planner.py: checklist")]),
                unsafe_allow_html=True)
    st.markdown(panels.panel_html("Noise", [("—", "phase 2", "noise.py: stop floor, ToD ratio, ER10")]),
                unsafe_allow_html=True)


@st.fragment(run_every=2.0)
def bottom_panel():
    state, _ = runner.snapshot()
    t1, t2, t3 = st.tabs(["Alert log", "Signals today", "Journal / MAE edge"])
    with t1:
        st.caption("Alerts arrive in phase 4.")
    with t2:
        df = panels.signals_frame(state)
        if df.empty:
            st.caption("No signals yet today.")
        else:
            st.dataframe(df, width="stretch", height=260, hide_index=True)
    with t3:
        st.caption("Journal and MAE/MFE edge panel arrive in phase 4.")


with left:
    main_panel()
with right:
    side_panel()
bottom_panel()
