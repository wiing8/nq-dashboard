"""Spec test 3: BarBuilder."""
import pandas as pd

from dashboard.bars import BarBuilder
from dashboard.feeds.base import Tick
from helpers import ts


def feed(bb, ticks):
    out = []
    for t, p, *s in ticks:
        out += bb.on_tick(Tick(ts(t), p, s[0] if s else 1))
    return out


def test_ticks_to_ohlcv():
    bb = BarBuilder(grace_s=2)
    closed = feed(bb, [("2025-10-15 10:00:00.1", 100.0, 2), ("2025-10-15 10:00:20", 103.0, 1),
                       ("2025-10-15 10:00:40", 99.5, 4), ("2025-10-15 10:00:59.9", 101.25, 3)])
    assert closed == []                       # not closed until 10:01:02
    assert bb.forming().close == 101.25
    closed = bb.on_clock(ts("2025-10-15 10:01:01.9"))
    assert closed == []
    closed = bb.on_clock(ts("2025-10-15 10:01:02"))
    assert len(closed) == 1
    b = closed[0]
    assert (b.ts, b.open, b.high, b.low, b.close, b.volume) == (ts("2025-10-15 10:00"), 100.0, 103.0, 99.5, 101.25, 10)


def test_out_of_order_ticks_within_grace():
    bb = BarBuilder(grace_s=2)
    feed(bb, [("2025-10-15 10:00:00", 100.0), ("2025-10-15 10:00:30", 101.0),
              ("2025-10-15 10:01:00.5", 105.0),       # next minute starts
              ("2025-10-15 10:00:59.0", 98.0),        # arrives late (1.5 s behind), still in 10:00
              ("2025-10-15 10:00:10", 97.0)])         # earlier timestamp, arrives later: not the open
    closed = bb.on_clock(ts("2025-10-15 10:01:02"))
    b = closed[0]
    assert b.open == 100.0 and b.low == 97.0 and b.close == 98.0 and b.high == 101.0
    # a tick for 10:00 after the bar closed is dropped, not folded into 10:01
    feed(bb, [("2025-10-15 10:00:59.9", 50.0)])
    assert bb.dropped_late == 1
    assert bb.forming().low == 105.0


def test_maintenance_hour_skipped():
    bb = BarBuilder(grace_s=2)
    closed = feed(bb, [("2025-10-15 16:59:30", 100.0), ("2025-10-15 17:00:05", 101.0),
                       ("2025-10-15 17:30:00", 102.0), ("2025-10-15 18:00:01", 103.0),
                       ("2025-10-15 18:01:05", 104.0)])
    assert [b.ts for b in closed] == [ts("2025-10-15 16:59"), ts("2025-10-15 18:00")]
    assert bb.dropped_maintenance == 2
    assert closed[1].open == 103.0


def test_session_crossing_midnight():
    bb = BarBuilder(grace_s=2)
    closed = feed(bb, [("2025-10-14 23:59:10", 100.0), ("2025-10-14 23:59:50", 100.5),
                       ("2025-10-15 00:00:05", 101.0), ("2025-10-15 00:01:03", 102.0)])
    assert [b.ts for b in closed] == [ts("2025-10-14 23:59"), ts("2025-10-15 00:00")]
    from pattern_engine.levels import trade_date
    td = trade_date(pd.DatetimeIndex([b.ts for b in closed]))
    assert td.nunique() == 1 and td.iloc[0] == pd.Timestamp("2025-10-15")


def test_gap_closes_bar_on_clock_without_new_ticks():
    bb = BarBuilder(grace_s=2)
    feed(bb, [("2025-10-15 10:00:10", 100.0)])
    assert bb.on_clock(ts("2025-10-15 10:05:00"))[0].ts == ts("2025-10-15 10:00")
    assert bb.forming() is None
