"""Phase 5: engine work per closed bar stays under 300 ms (p95) on 09:30-11:30 replay."""
import numpy as np
import pytest

from dashboard.config import load_config
from dashboard.feeds import ReplayFeed
from dashboard.runner import Runner
from helpers import PARQUET

pytestmark = [pytest.mark.slow, pytest.mark.skipif(not PARQUET.exists(), reason="no parquet")]


def test_engine_p95_under_300ms():
    feed = ReplayFeed(PARQUET, "2025-10-15", start="09:30", realtime=False)
    feed.stream = feed.stream.iloc[:120]
    r = Runner(load_config(), feed, db_path=":memory:")
    ms = []
    r.listeners.append(lambda s: ms.append(s.engine_ms))
    r._run()
    assert r.error is None
    p95 = float(np.percentile(ms, 95))
    print(f"engine ms p50 {np.percentile(ms, 50):.0f} p95 {p95:.0f} max {max(ms):.0f}")
    assert p95 < 300, p95
