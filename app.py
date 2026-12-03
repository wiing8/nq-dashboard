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


# ------------------------------------------------------------------ helpers
from dataclasses import replace as _replace  # noqa: E402

from dashboard import challenge, news as news_mod, planner, status as status_mod  # noqa: E402

ss = st.session_state
for k, v in {"pnl": 0.0, "losses": 0, "edge_pp": 0, "pl_side": "long", "pl_entry": 0.0, "pl_stop": 0.0,
             "pl_target": 0.0, "pl_setup": "", "pl_order": "market", "pl_one_shot": False}.items():
    ss.setdefault(k, v)


def account_now(state):
    n = state.noise or {}
    pnl, losses, peak = float(ss.pnl), int(ss.losses), None
    if mode == "live" and hasattr(runner.feed, "account_snapshot"):
        a = runner.feed.account_snapshot()
        pnl, losses = a["pnl"], a["losses"]
        ss["_peak"] = max(ss.get("_peak", 0.0), pnl)
        peak = ss["_peak"]
    return challenge.account_state(cfg, pnl=pnl, peak_pnl=peak, losses=losses, stop_floor=n.get("stop_floor"),
                                   edge=ss.edge_pp / 100)


def live_card(state, acct):
    """Engine card + live account line (account inputs change between bar closes)."""
    if not state.card:
        return state
    card, help_ = status_mod.build_card(_replace(state, challenge=acct), cfg)
    return _replace(state, card=card, card_help=help_)


def planner_overlay():
    if ss.pl_entry and ss.pl_stop:
        return chart_mod.make_noise_overlay(ss.pl_entry, ss.pl_side)
    return chart_mod.make_noise_overlay()


# ------------------------------------------------------------------ layout
left, right = st.columns([2.35, 1], gap="small")
news_cfg = cfg.get("news", {})


@st.fragment(run_every=1.0)
def main_panel():
    state, live = runner.snapshot()
    acct = account_now(state)
    st.markdown(panels.header_html(state, live), unsafe_allow_html=True)
    if live.error:
        if "\n" in live.error:
            st.error("Runner error"); st.code(live.error)
        else:
            st.error(live.error)
    if live.now is not None:
        st.markdown(panels.news_html(news_mod.from_cfg(cfg, live.now, runner.news_df)), unsafe_allow_html=True)
    st.markdown(panels.status_card_html(live_card(state, acct)), unsafe_allow_html=True)
    overlays = [chart_mod.overlay_vwap, planner_overlay(),
                chart_mod.make_news_overlay(runner.news_df, news_cfg.get("lockout_before_min", 5),
                                            news_cfg.get("lockout_after_min", 5))]
    fig = chart_mod.build_chart(state, live, tf=ss.get("tf", "1m"), n_bars=ss.get("n_bars", 180),
                                overlays=overlays)
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key="chart")


@st.fragment(run_every=2.0)
def account_panel():
    state, _ = runner.snapshot()
    st.markdown(panels.account_panel_html(account_now(state)), unsafe_allow_html=True)


def account_inputs():
    with st.expander("Account inputs" + (" (manual, replay)" if mode == "replay" else ""), expanded=False):
        if mode == "live":
            a = runner.feed.account_snapshot()
            st.caption(f"Live from user hub: realized ${a['realized']:,.0f} · unrealized ${a['unrealized']:,.0f} · "
                       f"{len(a['fills'])} fills · {a['losses']} losses")
        c1, c2 = st.columns(2)
        c1.number_input("Day P&L $ (replay only)" if mode == "live" else "Day P&L $", step=50.0, key="pnl", help="Realized + unrealized. Live mode: from user hub.")
        c2.number_input("Losses today", min_value=0, step=1, key="losses",
                        help=f"Day over after {cfg['account'].get('max_losses_per_day', 2)} losses")
        st.slider("Assumed edge (+pp win rate)", 0, 15, key="edge_pp",
                  help="Added to the no-edge win probability stop/(stop+target) in the pass-odds DP")


def _prefill():
    """One click on a signal or level fills the planner."""
    pick = ss.get("pl_pick")
    state = runner.state
    if not pick or pick == "—":
        return
    kind, i = pick.split(":", 1)
    if kind == "sig":
        s = state.signals[int(i)]
        ss.pl_side, ss.pl_entry, ss.pl_stop, ss.pl_target = s["side"], float(s["entry"]), float(s["stop"]), float(s["target"])
        ss.pl_setup, ss.pl_order = s["setup"], s["order"]
    else:
        lv = state.levels[int(i)]
        price = state.last_price
        nf = (state.noise or {}).get("stop_floor", 10.0)
        p = lv["price"]
        side = "long" if p < price else "short"
        sg = 1 if side == "long" else -1
        ss.pl_side, ss.pl_order, ss.pl_setup = side, "limit", ""
        ss.pl_entry = round(p * 4) / 4
        ss.pl_stop = round((p - sg * max(nf, 2)) * 4) / 4
        ss.pl_target = round((p + sg * 2 * max(nf, 2)) * 4) / 4


@st.fragment
def planner_panel():
    state, live = runner.snapshot()
    st.markdown('<div class="nq-panel" style="margin-bottom:2px"><h4>Trade planner</h4></div>', unsafe_allow_html=True)
    opts = ["—"] + [f"sig:{i}" for i in range(len(state.signals))][-12:][::-1] + \
           [f"lvl:{i}" for i, lv in enumerate(state.levels) if lv.get("kind") not in ("vwap", "fvg")]

    def label(o):
        if o == "—":
            return "prefill from signal / level…"
        k, i = o.split(":", 1)
        if k == "sig":
            s = state.signals[int(i)]
            return f"{pd.Timestamp(s['time']):%H:%M} {s['tf']} {s['setup']} {s['side']} @ {s['entry']:,.2f}"
        lv = state.levels[int(i)]
        return f"level: {lv['name']} {lv['price']:,.2f}"
    st.selectbox("Prefill", opts, format_func=label, key="pl_pick", on_change=_prefill, label_visibility="collapsed")
    c1, c2, c3 = st.columns(3)
    c1.radio("Side", ["long", "short"], key="pl_side", horizontal=True)
    c2.selectbox("Order", ["market", "limit"], key="pl_order", help="limit = limit-on-retest (enables chase check)")
    c3.selectbox("Setup", ["", "A", "B", "C", "D"], key="pl_setup", format_func=lambda x: x or "none", help="Tag for the regime check")
    c1, c2, c3 = st.columns(3)
    c1.number_input("Entry", step=0.25, key="pl_entry", format="%.2f")
    c2.number_input("Stop", step=0.25, key="pl_stop", format="%.2f")
    c3.number_input("Target", step=0.25, key="pl_target", format="%.2f")
    st.checkbox("One-shot mode (R ≥ 3.3)", key="pl_one_shot")
    if not (ss.pl_entry and ss.pl_stop and ss.pl_target):
        st.caption("Enter entry / stop / target, or prefill from a signal or level.")
        return
    acct = account_now(state)
    nw = news_mod.from_cfg(cfg, live.now, runner.news_df) if live.now is not None else {}
    ctx = planner.Context(
        now=live.now or state.ts, price=live.last_price or state.last_price,
        regime=state.regime_5m or state.regime_1m, levels=list(state.levels),
        stop_floor=(state.noise or {}).get("stop_floor"),
        sweep_p75=(state.noise or {}).get("sweep_overshoot", {}).get("p75"),
        news_locked=bool(nw.get("locked")), pnl=float(ss.pnl), room_usd=acct["room_usd"], edge=ss.edge_pp / 100)
    res = planner.evaluate(planner.Plan(ss.pl_side, float(ss.pl_entry), float(ss.pl_stop), float(ss.pl_target),
                                        ss.pl_setup or None, ss.pl_order, bool(ss.pl_one_shot)), ctx, cfg)
    st.markdown(panels.checklist_html(res), unsafe_allow_html=True)
    st.caption(f"Checked at {ctx.now:%H:%M:%S} ET · price {ctx.price:,.2f} · re-checks on any input change")


@st.fragment(run_every=2.0)
def noise_panel():
    state, _ = runner.snapshot()
    st.markdown(panels.noise_panel_html(state.noise), unsafe_allow_html=True)
    st.markdown(panels.regime_panel_html(state), unsafe_allow_html=True)


@st.fragment(run_every=2.0)
def bottom_panel():
    state, _ = runner.snapshot()
    t1, t2, t3 = st.tabs(["Alert log", "Signals today", "Journal / MAE edge"])
    with t1:
        st.caption("Alerts arrive in phase 4 (setup alerts from 5m closes only).")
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
    account_panel()
    account_inputs()
    planner_panel()
    noise_panel()
bottom_panel()
