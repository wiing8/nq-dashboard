"""Spec test 7: news lockout window boundaries."""
import pandas as pd

from dashboard.news import load_calendar, lockout
from helpers import ROOT, ts

EV = pd.DataFrame({"ts": [ts("2025-10-15 08:30")], "name": ["CPI"], "impact": ["high"]})


def test_boundaries_inclusive():
    assert not lockout(ts("2025-10-15 08:24:59"), EV)["locked"]
    assert lockout(ts("2025-10-15 08:25"), EV)["locked"]
    assert lockout(ts("2025-10-15 08:35"), EV)["locked"]
    assert not lockout(ts("2025-10-15 08:35:01"), EV)["locked"]


def test_countdown_and_alert():
    s = lockout(ts("2025-10-15 08:23:30"), EV)
    assert s["alert_due"] and s["countdown_s"] == 390 and s["next_name"] == "CPI"
    assert not lockout(ts("2025-10-15 08:22:59"), EV)["alert_due"]
    assert not lockout(ts("2025-10-15 08:25"), EV)["alert_due"]   # lockout already started


def test_engine_regime_news_lock():
    from pattern_engine.regime import news_mask
    idx = pd.date_range("2025-10-15 08:20", "2025-10-15 08:40", freq="1min", tz="America/New_York")
    m = news_mask(idx, [ts("2025-10-15 08:30")])
    assert list(idx[m]) == list(pd.date_range("2025-10-15 08:25", "2025-10-15 08:35", freq="1min", tz="America/New_York"))


def test_calendar_loads_high_only():
    p = ROOT / "data" / "us_calendar.csv"
    if not p.exists():
        return
    c = load_calendar(p)
    assert set(c["impact"]) == {"high"} and str(c["ts"].dt.tz) == "America/New_York"
