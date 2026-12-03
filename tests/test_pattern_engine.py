import numpy as np
import pandas as pd
import pytest

from pattern_engine import analyze, scan, report, backtest, PATTERNS
from pattern_engine import candles, indicators, levels


def make_bars(days=6, freq="5min", seed=7, start="2026-11-16 18:00"):
    """Synthetic NQ-like 5m bars with alternating trend/range stretches."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days * 276, freq=freq, tz="America/New_York")
    idx = idx[~((idx.hour == 17))]  # daily maintenance break
    n = len(idx)
    drift = np.where((np.arange(n) // 150) % 3 == 0, 0.6, np.where((np.arange(n) // 150) % 3 == 1, -0.5, 0.0))
    steps = drift + rng.normal(0, 6, n)
    close = 21000 + np.cumsum(steps)
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 1.0, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 3, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 3, n))
    vol = rng.integers(200, 3000, n)
    q = lambda a: np.round(a / 0.25) * 0.25
    return pd.DataFrame({"Open": q(open_), "High": q(high), "Low": q(low), "Close": q(close), "Volume": vol}, index=idx)


def bars_from(ohlc):
    idx = pd.date_range("2026-11-18 09:30", periods=len(ohlc), freq="5min", tz="America/New_York")
    return pd.DataFrame(ohlc, columns=["open", "high", "low", "close"], index=idx)


# ---------------------------------------------------------------- indicators
def test_atr_matches_manual_true_range():
    df = bars_from([(10, 12, 9, 11), (11, 15, 10, 14), (14, 14, 8, 9)])
    tr = indicators.true_range(df)
    assert list(tr) == [3, 5, 6]


def test_adx_bounds_and_trend_response():
    df = make_bars().rename(columns=str.lower)
    a = indicators.adx(df)["adx"].dropna()
    assert a.between(0, 100).all()
    up = bars_from([(100 + i, 101.5 + i, 99.5 + i, 101 + i) for i in range(80)])
    assert indicators.adx(up)["adx"].iloc[-1] > 40


def test_macd_streak_counts():
    s = pd.Series([0, 1, 2, 3, 2, 1, 1.5])
    assert list(indicators.macd_hist_streak(s)) == [0, 1, 2, 3, -1, -2, 1]


# ---------------------------------------------------------------- candles
def _downtrend_then(rows):
    pre = [(110 - 2 * i, 110.5 - 2 * i, 107.5 - 2 * i, 108 - 2 * i) for i in range(10)]
    return bars_from(pre + rows)


def test_bullish_engulfing_detected():
    df = _downtrend_then([(90, 90.5, 87, 88), (87.5, 92, 87, 91.5)])
    p = candles.detect(df)
    assert p["engulfing_bull"].iloc[-1]
    assert not p["engulfing_bear"].iloc[-1]


def test_bearish_engulfing_needs_uptrend():
    df = _downtrend_then([(88, 90.5, 87.5, 90), (90.5, 91, 86, 86.5)])
    assert not candles.detect(df)["engulfing_bear"].iloc[-1]


def test_hammer_vs_hanging_man_by_context():
    hammer = (88, 88.6, 82, 88.5)  # long lower wick, body at top
    p = candles.detect(_downtrend_then([hammer]))
    assert p["pin_bull"].iloc[-1] and p["takuri"].iloc[-1]
    up = [(100 + 2 * i, 102.5 + 2 * i, 99.5 + 2 * i, 102 + 2 * i) for i in range(10)]
    p2 = candles.detect(bars_from(up + [(122, 122.6, 116, 122.5)]))
    assert p2["hanging_man"].iloc[-1] and not p2["pin_bull"].iloc[-1]


def test_inside_bar_and_false_breakout():
    df = _downtrend_then([(90, 95, 85, 86), (88, 92, 87, 90), (89, 91, 84, 88)])
    p = candles.detect(df)
    assert p["inside_bar"].iloc[-2]
    assert p["ib_false_break_bull"].iloc[-1]


def test_nr4():
    df = bars_from([(10, 14, 8, 12), (12, 15, 9, 13), (13, 16, 10, 12), (12, 13, 11.5, 12.5)])
    assert candles.detect(df)["nr4"].iloc[-1]


def test_doji_variants():
    df = _downtrend_then([(88, 88.1, 84, 88), (88, 92, 87.95, 88.05)])
    p = candles.detect(df)
    assert p["dragonfly_doji"].iloc[-2]
    assert p["gravestone_doji"].iloc[-1]


def test_activation_requires_break():
    df = _downtrend_then([(90, 90.5, 87, 88), (87.5, 92, 87, 91.5), (91.5, 93, 91, 92.5)])
    pats = candles.detect(df)
    act = candles.activated(df, pats)
    assert act["engulfing_bull"].iloc[-1]


def test_patterns_table_complete():
    df = make_bars().rename(columns=str.lower)
    p = candles.detect(df)
    assert list(p.columns) == list(PATTERNS)
    assert p.dtypes.eq(bool).all()


# ---------------------------------------------------------------- levels
def test_prior_day_levels_use_previous_session():
    df = levels.to_et(make_bars().rename(columns=str.lower))
    lv = levels.prior_day_levels(df)
    td = levels.trade_date(df.index)
    day2 = td.unique()[1]
    day1 = td.unique()[0]
    assert lv.loc[td == day2, "pdh"].iloc[0] == df.loc[(td == day1).values, "high"].max()


def test_asia_levels_not_visible_before_session_ends():
    df = levels.to_et(make_bars().rename(columns=str.lower))
    s = levels.session_levels(df)
    during = (df.index.hour >= 20) & (df.index.hour < 24)
    assert s.loc[during, "asia_high"].isna().all()
    after = (df.index.hour >= 1) & (df.index.hour < 16)
    assert s.loc[after, "asia_high"].notna().any()


def test_fvg_detected():
    df = bars_from([(10, 11, 9, 10.5), (10.5, 15, 10.4, 14.8), (14.8, 16, 12, 15.5), (15.5, 16.5, 14, 16)])
    f = levels.fvgs(df)
    assert f["bull_fvg_bot"].iloc[2] == 11 and f["bull_fvg_top"].iloc[2] == 12


# ---------------------------------------------------------------- pipeline
@pytest.fixture(scope="module")
def frame():
    return analyze(make_bars())


def test_analyze_columns(frame):
    for col in ["atr", "adx", "kc_upper", "regime", "pdh", "swing_high", "sweep_low",
                "bull_fvg_top", "trigger_long", "pat_engulfing_bear"]:
        assert col in frame


def test_regime_values(frame):
    vals = set(frame["regime"].dropna().unique())
    assert vals <= {"TREND_UP", "TREND_DOWN", "RANGE", "CHOP", "TRANSITION", "NEWS_LOCK"}
    assert len(vals) >= 3


def test_news_lock():
    bars = make_bars()
    ev = pd.Timestamp("2026-11-18 08:30")
    f = analyze(bars, news_events=[ev])
    win = f.loc["2026-11-18 08:25":"2026-11-18 08:35", "regime"]
    assert (win == "NEWS_LOCK").all()


def test_signals_are_well_formed(frame):
    s = scan(frame)
    assert not s.empty
    longs, shorts = s[s.side == "long"], s[s.side == "short"]
    assert (longs.stop < longs.entry).all() and (longs.target > longs.entry).all()
    assert (shorts.stop > shorts.entry).all() and (shorts.target < shorts.entry).all()
    assert (s.planned_r >= 2.0 - 1e-9).all()
    assert set(s.setup) <= {"A", "B", "C", "D"}
    for _, r in s.iterrows():
        from pattern_engine.regime import ALLOWED_SETUPS
        assert r.setup in ALLOWED_SETUPS[r.regime]


def test_no_lookahead(frame):
    """Truncating the data must not change any earlier value or signal."""
    bars = make_bars()
    cut = len(bars) - 137
    short = analyze(bars.iloc[:cut])
    cols = ["atr", "adx", "kc_mid", "regime", "pdh", "asia_high", "swing_high",
            "bull_fvg_top", "trigger_long", "trigger_short", "sweep_low", "sweep_high"]
    a = short[cols]
    b = frame[cols].iloc[:cut]
    pd.testing.assert_frame_equal(a, b, check_freq=False)
    s_full = scan(frame)
    s_short = scan(short)
    s_full = s_full[s_full.time <= short.index[-1]].reset_index(drop=True)
    pd.testing.assert_frame_equal(s_short.reset_index(drop=True), s_full)


def test_backtest_runs(frame):
    s = scan(frame)
    trades = backtest.simulate(frame, s)
    assert len(trades) == len(s)
    done = trades[trades.filled & trades.exit_reason.isin(["stop", "target"])]
    assert ((done.exit_reason == "stop") == (done.result_r <= -0.99)).all()
    summ = backtest.summarize(trades)
    assert "ALL" in summ.index
    ps = backtest.pattern_stats(frame)
    assert {"nq_hit_rate", "book_hit_rate"} <= set(ps.columns)


def test_stop_counted_first_on_ambiguous_bar():
    f = bars_from([(100, 101, 99, 100)] * 3 + [(100, 120, 80, 100)])
    f["atr"] = 1.0
    sigs = pd.DataFrame([dict(time=f.index[2], setup="A", side="long", order="market", entry=100.0,
                              stop=95.0, target=110.0, target_level="x", planned_r=2.0, risk_pts=5.0,
                              regime="TREND_UP", location="x", trigger="x")])
    t = backtest.simulate(f, sigs)
    assert t.exit_reason.iloc[0] == "stop" and t.result_r.iloc[0] == -1.0


def test_status_report(frame):
    rep = report(frame, scan(frame))
    for k in ["regime", "bias", "nearest_above", "nearest_below", "setup_status", "waiting_for", "next"]:
        assert k in rep and isinstance(rep[k], str)


def test_thesis_composite_runs():
    df = make_bars().rename(columns=str.lower)
    s = indicators.thesis_composite(df)
    assert s.notna().sum() > 100 and np.isfinite(s.dropna()).all()


def test_min_stop_distance(frame):
    s = scan(frame)
    atr_at = frame["atr"].reindex(s.time).to_numpy()
    assert (s.risk_pts.to_numpy() >= 0.5 * atr_at - 0.25).all()


def test_setup_c_fires_in_range():
    from pattern_engine.signals import ScanConfig
    s = scan(analyze(make_bars(days=12, seed=3)), ScanConfig(min_r=1.0))
    c = s[s.setup == "C"]
    assert not c.empty and (c.regime == "RANGE").all() and (c.target_level == "kc_mid").all()
