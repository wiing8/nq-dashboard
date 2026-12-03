"""Spec test 8: ReplayFeed runs a full day of nq_1m.parquet at 60x with no
errors and produces signals. Plus: the rebuilt bars equal the source bars, and
pacing really runs at the requested speed."""
import time

import pandas as pd
import pytest

from dashboard.config import load_config
from dashboard.feeds import ReplayFeed
from dashboard.feeds.replay_feed import load_bars
from dashboard.runner import Runner
from helpers import PARQUET

pytestmark = pytest.mark.skipif(not PARQUET.exists(), reason="data/nq_1m.parquet not present")
DATE = "2025-10-15"


@pytest.fixture(scope="module")
def bars():
    return load_bars(PARQUET)


def test_pacing_matches_speed(bars):
    feed = ReplayFeed(PARQUET, DATE, speed=60, start="10:00", bars=bars)
    feed.stream = feed.stream.iloc[:3]
    ticks = []
    t0 = time.monotonic()
    feed.run(lambda t: ticks.append(t), lambda now: None)
    elapsed = time.monotonic() - t0
    # 3 bars = sim 00:00 -> 03:02 minus the first tick ~= 182 s / 60 = ~3.0 s
    assert 2.6 < elapsed < 4.0, elapsed
    assert len(ticks) == 12


@pytest.mark.slow
def test_full_day_replay_60x(bars):
    cfg = load_config()
    feed = ReplayFeed(PARQUET, DATE, speed=60, bars=bars, realtime=False)   # 60x pacing skipped for CI time
    runner = Runner(cfg, feed, db_path=":memory:")
    runner._run()
    assert runner.error is None, runner.error
    assert runner.bars_closed == len(feed.stream) == 1380
    st = runner.state
    assert st.ts == pd.Timestamp(f"{DATE} 16:59", tz="America/New_York")
    assert len(st.signals) > 0 and {s["tf"] for s in st.signals} == {"1m", "5m"}
    assert st.card["Status"] and st.regime_5m
    got = runner.store.frame().loc[feed.stream.index[0]:]
    pd.testing.assert_frame_equal(got, feed.stream, check_dtype=False, check_names=False, check_freq=False)
