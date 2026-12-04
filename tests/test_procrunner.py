"""Engine in a child process: states and live data arrive, commands work, stop is clean."""
import time

import pytest

from dashboard.config import load_config
from dashboard.procrunner import ProcRunner
from helpers import PARQUET

pytestmark = pytest.mark.skipif(not PARQUET.exists(), reason="no parquet")


def wait(cond, timeout=60):
    t0 = time.time()
    while not cond() and time.time() - t0 < timeout:
        time.sleep(0.1)
    return cond()


def test_proc_runner_replay():
    cfg = load_config()
    spec = {"mode": "replay", "path": str(PARQUET), "date": "2025-10-15", "speed": 60, "start": "09:40"}
    r = ProcRunner(cfg, spec).start()
    try:
        assert wait(lambda: r.state.ts is not None)
        t0 = r.state.ts
        assert wait(lambda: r.state.ts is not None and r.state.ts > t0, 20)   # bars close in the child
        st, live = r.snapshot()
        assert live.mode == "replay" and live.status.level == "green" and live.error is None
        assert st.frame_1m is not None and len(st.frame_1m) <= 1500 and st.noise and st.card
        assert st.engine_ms < 300, st.engine_ms
        r.feed.paused = True
        time.sleep(1.0)
        t1 = r.state.ts
        time.sleep(3.0)
        assert r.state.ts == t1 and r.snapshot()[1].paused
        r.feed.paused = False
        assert wait(lambda: r.state.ts > t1, 20)
    finally:
        r.stop()
    assert not r.alive
