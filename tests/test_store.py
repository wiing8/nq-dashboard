import pandas as pd

from dashboard.feeds.base import Bar
from dashboard.store import BarStore
from helpers import ts


def test_ring_buffer_keeps_last_n_trading_days(tmp_path):
    s = BarStore(tmp_path / "t.db", history_days=2)
    for day in ("2025-10-13", "2025-10-14", "2025-10-15"):
        for hm in ("09:30", "09:31"):
            s.append(Bar(ts(f"{day} {hm}"), 1, 2, 0.5, 1.5, 10))
    f = s.frame()
    assert len(f) == 4 and f.index[0] == ts("2025-10-14 09:30")
    assert len(s.load_db()) == 6                 # SQLite keeps everything
    s.append(Bar(ts("2025-10-15 09:31"), 1, 2, 0.5, 1.5, 10))   # duplicate ignored
    assert len(s.frame()) == 4
