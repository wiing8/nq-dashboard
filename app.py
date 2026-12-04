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
LEVEL_MODES = ["key", "+opens/ranges", "+EQH/EQL", "all"]
st.set_page_config(page_title="NQ Live Dashboard", layout="wide", initial_sidebar_state="collapsed")
st.markdown(panels.CSS, unsafe_allow_html=True)


@st.cache_resource(show_spinner="Starting engine…")
def get_runner(mode: str, path: str | None, date: str | None, speed: float, start: str | None,
               config: str | None):
    from dashboard.journal import ManualTrade
    from dashboard.news import load_calendar
    from dashboard.store import BarStore
    cfg = load_config(config)
    spec = {"mode": mode, "path": str(path) if path else None, "date": date, "speed": speed, "start": start}
    npath = resolve(cfg.get("news", {}).get("path", "data/us_calendar.csv"))
    news_df = load_calendar(npath) if npath.exists() else None
    if cfg.get("engine", {}).get("process", True):
        from dashboard.procrunner import ProcRunner
        runner = ProcRunner(cfg, spec, news_df=news_df)
    else:                                     # single process (debugging)
        from dashboard.alerts import AlertManager
        from dashboard.procrunner import make_feed
        from dashboard.runner import Runner
        runner = Runner(cfg, make_feed(cfg, spec), db_path=":memory:" if mode == "replay" else None,
                        news_events=news_df)
        runner.alerts = AlertManager(cfg, desktop=bool(cfg.get("alerts", {}).get("desktop")))
        runner.alerts.store = runner.store
        runner.listeners.append(runner.alerts.on_state)
    # the journal lives on the UI side
    runner.jstore = BarStore(":memory:" if mode == "replay" else resolve("data/journal.db"),
                             contract=cfg["instrument"]["symbol"])
    runner.manual_trades = [ManualTrade.from_json(j) for j in runner.jstore.load_journal()]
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
    st.select_slider("Levels on chart", options=LEVEL_MODES, value="all",
                     key="lvl_mode", help="key = PDH/PDL, Asia, London. Swept EQH/EQL and swings are always hidden.")
    if mode == "replay":
        new_speed = st.slider("Replay speed (×)", 1, 60, int(runner.feed.speed), key="speed")
        runner.feed.speed = float(new_speed)
        c1, c2 = st.columns(2)
        if c1.button("Pause" if not runner.feed.paused else "Resume", width="stretch"):
            runner.feed.paused = not runner.feed.paused
        if c2.button("Restart", width="stretch"):
            runner.stop()
            get_runner.clear()
            st.session_state.pop("_alert_seq", None)
            st.rerun()


# ------------------------------------------------------------------ helpers
from dataclasses import replace as _replace  # noqa: E402

from dashboard import alerts as alerts_mod, challenge, journal, news as news_mod, planner, status as status_mod  # noqa: E402,E501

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
                                overlays=overlays, max_priority=LEVEL_MODES.index(ss.get("lvl_mode", "all")))
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key="chart")


@st.fragment(run_every=2.0)
def account_panel():
    state, live = runner.snapshot()
    acct = account_now(state)
    st.markdown(panels.account_panel_html(acct), unsafe_allow_html=True)
    if live.now is not None:
        runner.alerts.check_account(acct, live.now, (acct["stop_pts"] + acct["cost"]) * acct["pv"])
    if "_alert_seq" not in ss:
        ss["_alert_seq"] = runner.alerts.last_seq      # don't replay old alerts on page load
    new = runner.alerts.since(ss["_alert_seq"])
    if new:
        ss["_alert_seq"] = new[-1].seq
        for a in new[-3:]:
            st.toast(f"{a.kind.upper()}: {a.msg}", icon="🔔")
        if cfg.get("alerts", {}).get("sound", True):
            st.audio(alerts_mod.beep_wav(1046 if any(a.level == "critical" for a in new) else 880),
                     format="audio/wav", autoplay=True)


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
    if (live.now or state.ts) is None:
        st.caption("Waiting for the engine…")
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


def alert_frame():
    rows = [{"time": a.ts.strftime("%H:%M"), "kind": a.kind, "level": a.level, "message": a.msg}
            for a in reversed(runner.alerts.log)]
    return pd.DataFrame(rows)


def journal_frame(state, live):
    bars = state.frame_1m if state.frame_1m is not None else pd.DataFrame()
    trades = [journal.manual_to_dict(m) for m in runner.manual_trades]
    if mode == "live" and hasattr(runner.feed, "account_snapshot"):
        trades += journal.group_fills(journal.fills_from_projectx(runner.feed.account_snapshot()["fills"]))
    if not trades or bars.empty:
        return pd.DataFrame()
    return journal.build(trades, bars, cfg, state, runner.news_df, now=live.now)


@st.fragment(run_every=2.0)
def bottom_panel():
    state, live = runner.snapshot()
    t1, t2, t3 = st.tabs(["Alert log", "Signals today", "Journal / MAE edge"])
    with t1:
        df = alert_frame()
        tfs = ", ".join(cfg.get("alerts", {}).get("setup_timeframes", ["5m"]))
        st.caption(f"Setup alerts from {tfs} closes; sweeps of key levels; 5m regime changes; news in 2 min; "
                   "room below one stop. Each fires once.")
        if df.empty:
            st.caption("No alerts yet.")
        else:
            st.dataframe(df, width="stretch", height=240, hide_index=True)
    with t2:
        df = panels.signals_frame(state)
        if df.empty:
            st.caption("No signals yet today.")
        else:
            st.dataframe(df, width="stretch", height=260, hide_index=True,
                         column_config=panels.column_config(panels.SIGNAL_HELP))
    with t3:
        jdf = journal_frame(state, live)
        edge = journal.edge_summary(jdf, cfg, state.last_price) if len(jdf) else None
        c1, c2 = st.columns([1.6, 1])
        with c1:
            if jdf.empty:
                st.caption("No trades yet. " + ("Fills from the user hub appear here." if mode == "live"
                                                 else "Log replay trades with the form on the right."))
            else:
                show = jdf.drop(columns=["id"]).copy()
                for c in ("entry_ts", "exit_ts"):
                    show[c] = pd.to_datetime(show[c]).dt.strftime("%H:%M")
                st.dataframe(show.round(2), width="stretch", height=260, hide_index=True,
                             column_config=panels.column_config(panels.JOURNAL_HELP))
                st.download_button("Export CSV", journal.to_csv(jdf), "journal.csv", "text/csv")
        with c2:
            if edge is not None:
                st.markdown(f"**Edge panel** · {edge['verdict']}",
                            help="Random-entry baseline from the 5-year 1m study: winners that reached +20 pts "
                                 "went a median 14.9 pts (p75 ≈ 35) against first, scaled to price. If your "
                                 "winners' heat isn't clearly lower, the entries have no measurable edge yet.")
                if edge["n_winners"]:
                    st.plotly_chart(panels.mae_hist(edge), width="stretch", config={"displayModeBar": False})
    if mode == "replay":
        journal_form(state, live)


@st.fragment
def journal_form(state, live):
    with st.expander("Log a replay trade (manual)"):
        now = live.now or state.ts
        if now is None:
            st.caption("Waiting for the engine…")
            return
        c = st.columns(6)
        side = c[0].radio("Side", ["long", "short"], key="j_side", horizontal=True)
        n = c[1].number_input("Contracts", 1, 20, int(cfg["account"].get("contracts", 1)), key="j_n")
        setup = c[2].selectbox("Setup", ["", "A", "B", "C", "D"], key="j_setup", format_func=lambda x: x or "none")
        e_t = c[3].text_input("Entry time ET", f"{now:%H:%M}", key="j_et")
        x_t = c[4].text_input("Exit time ET (blank = open)", "", key="j_xt")
        fees = c[5].number_input("Fees $", 0.0, step=1.0, key="j_fees")
        c = st.columns(4)
        e = c[0].number_input("Entry", value=float(ss.get("pl_entry") or (state.last_price or 0.0)), step=0.25,
                              format="%.2f", key="j_e")
        x = c[1].number_input("Exit", value=0.0, step=0.25, format="%.2f", key="j_x")
        sp = c[2].number_input("Stop", value=float(ss.get("pl_stop") or 0.0), step=0.25, format="%.2f", key="j_s")
        tg = c[3].number_input("Target", value=float(ss.get("pl_target") or 0.0), step=0.25, format="%.2f", key="j_t")
        if st.button("Add trade"):
            day = (now + pd.Timedelta(hours=6)).normalize() - pd.Timedelta(hours=6)

            def at(hm):
                h, m = map(int, hm.split(":"))
                t = now.normalize() + pd.Timedelta(hours=h, minutes=m)
                return t - pd.Timedelta(days=1) if t > now + pd.Timedelta(minutes=1) and t - pd.Timedelta(days=1) >= day else t
            try:
                et_, xt_ = at(e_t), (at(x_t) if x_t.strip() else None)
                if et_ > now or (xt_ is not None and (xt_ > now or xt_ < et_)):
                    raise ValueError(f"times must be ≤ {now:%H:%M} (feed clock) and exit after entry")
                m = journal.ManualTrade(side, at(e_t), float(e), at(x_t) if x_t.strip() else None,
                                        float(x) if x_t.strip() else None, int(n), sp or None, tg or None,
                                        setup or None, float(fees))
                runner.manual_trades.append(m)
                runner.jstore.save_journal(m.id, m.to_json())
                st.success(f"Logged {side} {n} @ {e:,.2f}")
            except Exception as ex:
                st.error(f"Could not log trade: {ex}")


with left:
    main_panel()
with right:
    account_panel()
    account_inputs()
    planner_panel()
    noise_panel()
bottom_panel()
