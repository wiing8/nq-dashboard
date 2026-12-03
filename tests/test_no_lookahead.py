"""Spec test 2: run the engine on replay data up to bar k and on the full data;
every State field for bars <= k is identical."""
import pandas as pd
import pytest

from dashboard.config import load_config
from dashboard.engine import Engine
from dashboard.feeds.base import Bar
from dashboard.feeds.replay_feed import load_bars
from dashboard.store import BarStore
from helpers import PARQUET, deep_equal

pytestmark = pytest.mark.skipif(not PARQUET.exists(), reason="data/nq_1m.parquet not present")


def run(cfg, hist, stream):
    eng = Engine(cfg, BarStore(":memory:"))
    eng.backfill(hist)
    states = {}
    for t, r in stream.iterrows():
        st = eng.on_bar(Bar(t, r.open, r.high, r.low, r.close, int(r.volume)))
        states[t] = st.compare_view()
    return states


def test_engine_has_no_lookahead():
    cfg = load_config()
    cfg["engine"]["max_bars_1m"] = 1200
    bars = load_bars(PARQUET).loc["2025-10-13 18:00":"2025-10-15 11:00"]
    split = pd.Timestamp("2025-10-15 09:00", tz="America/New_York")
    hist, stream = bars[bars.index < split], bars[bars.index >= split]
    k = 45
    full = run(cfg, hist, stream)
    part = run(cfg, hist, stream.iloc[:k])
    assert len(part) == k
    for t, sv in part.items():
        fv = full[t]
        bad = [f for f in sv if not deep_equal(sv[f], fv[f])]
        assert not bad, f"{t}: fields differ {bad}"
    assert len(full) > k   # the full run really saw bars the partial run never did
