"""Spec test 4: stop_floor on a hand-built series; baseline loads and scales with price."""
import pandas as pd
import pytest

from dashboard import noise
from dashboard.config import load_config


def bars(ranges, start="2025-10-15 10:00", price=27500.0):
    idx = pd.date_range(start, periods=len(ranges), freq="1min", tz="America/New_York")
    return pd.DataFrame({"open": price, "high": [price + r / 2 for r in ranges],
                         "low": [price - r / 2 for r in ranges], "close": price}, index=idx)


def test_stop_floor_hand_built():
    cfg = load_config()
    df = bars([100.0] * 10 + [10.0] * 10 + [20.0] * 10)    # last 20 bars: ten 10s, ten 20s -> mean 15
    n = noise.compute(df, cfg)
    assert n["avg_range_20"] == pytest.approx(15.0)
    assert n["stop_floor"] == pytest.approx(22.5)
    # 10:29 is in the 10:00 window: baseline 20.8 at 27,500
    assert n["window"] == "10:00"
    assert n["tod_ratio"] == pytest.approx(15.0 / 20.8)
    assert n["er10"] == 0.0                                 # flat closes


def test_baseline_loads_and_scales():
    cfg = load_config()
    b = noise.load_baseline(cfg)
    assert len(b) == 13 and b.loc["09:30", "median_range"] == 25.3 and b.loc["15:30", "devstop_2_2"] == 77.2
    s = noise.scaled_baseline(cfg, 13750.0)
    assert s.loc["09:30", "median_range"] == pytest.approx(12.65)
    n = noise.compute(bars([10.0] * 30, price=13750.0), cfg)
    assert n["tod_ratio"] == pytest.approx(10.0 / (20.8 / 2))
    assert n["sweep_overshoot"]["p75"] == pytest.approx(9.4 * n["tod_ratio"] * 0.5)


def test_outside_baseline_window():
    n = noise.compute(bars([10.0] * 30, start="2025-10-15 03:00"), load_config())
    assert n["tod_ratio"] is None and n["window"] is None


def test_kase_tr2():
    df = bars([4.0, 4.0, 4.0])
    df.loc[df.index[2], ["high", "close"]] = [27510.0, 27509.0]
    tr2 = noise.kase_tr2(df)
    assert tr2.iloc[2] == pytest.approx(27510.0 - 27498.0)
