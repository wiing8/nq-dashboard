import numpy as np
import pandas as pd
import pytest

from dashboard import journal
from dashboard.config import load_config
from helpers import ts

CFG = load_config()


def bars():
    idx = pd.date_range("2025-10-15 10:00", periods=10, freq="1min", tz="America/New_York")
    lows = [99, 95, 97, 100, 102, 104, 103, 105, 106, 104]
    highs = [101, 99, 100, 103, 106, 107, 108, 109, 110, 107]
    return pd.DataFrame({"open": 100.0, "high": highs, "low": lows, "close": [h - 1 for h in highs], "volume": 1},
                        index=idx, dtype=float)


def F(t, side, n, px, fee=0.0, i=None):
    return journal.Fill(ts(t), side, n, px, fee, i or t)


def test_group_fills_scale_in_out_and_flip():
    fills = [F("2025-10-15 10:00:10", "buy", 1, 100), F("2025-10-15 10:01:00", "buy", 1, 96),
             F("2025-10-15 10:05:00", "sell", 1, 104), F("2025-10-15 10:07:00", "sell", 3, 106),   # flips short 2
             F("2025-10-15 10:09:00", "buy", 2, 105)]
    t = journal.group_fills(fills)
    assert len(t) == 2
    assert t[0]["side"] == "long" and t[0]["entry"] == 98 and t[0]["exit"] == 105 and t[0]["contracts"] == 2
    assert t[1]["side"] == "short" and t[1]["entry"] == 106 and t[1]["exit"] == 105 and t[1]["contracts"] == 2


def test_open_trade_kept():
    t = journal.group_fills([F("2025-10-15 10:00:10", "sell", 2, 100)])
    assert t[0]["exit"] is None and t[0]["exit_ts"] is None


def test_mae_mfe_and_r():
    m = journal.ManualTrade("long", ts("2025-10-15 10:00:30"), 100.0, ts("2025-10-15 10:08:10"), 108.0, 2,
                            stop=90.0, target=120.0)
    r = journal.analyze(journal.manual_to_dict(m), bars(), CFG)
    assert r["mae_pts"] == 5 and r["mfe_pts"] == 10            # low 95, high 110 within 10:00..10:08
    assert r["pnl_pts"] == 8 and r["pnl_usd"] == 8 * 20 * 2
    assert r["r_planned"] == 2.0 and r["r_realized"] == pytest.approx(0.8)
    assert r["minutes"] == pytest.approx(7 + 40 / 60) and r["window"] == "10:00"
    s = journal.ManualTrade("short", ts("2025-10-15 10:04"), 104.0, ts("2025-10-15 10:06"), 103.0, 1)
    r = journal.analyze(journal.manual_to_dict(s), bars(), CFG)
    assert r["mae_pts"] == 4 and r["mfe_pts"] == 2


def test_rule_breaks():
    m = journal.ManualTrade("long", ts("2025-10-15 12:00"), 100.0, ts("2025-10-15 12:05"), 101.0, 3)
    news = pd.DataFrame({"ts": [ts("2025-10-15 12:03")], "name": ["x"], "impact": ["high"]})
    r = journal.analyze(journal.manual_to_dict(m), bars(), CFG, news_df=news)
    assert "lunch" in r["rule_breaks"] and "news lockout" in r["rule_breaks"] and "oversize" in r["rule_breaks"]


def test_projectx_fills_conversion():
    raw = [{"id": 1, "creationTimestamp": "2025-10-15T14:00:00Z", "side": 0, "size": 2, "price": 100.0, "fees": 2.8},
           {"id": 2, "creationTimestamp": "2025-10-15T14:05:00Z", "side": 1, "size": 2, "price": 103.0, "fees": 2.8},
           {"id": 3, "creationTimestamp": "2025-10-15T14:06:00Z", "side": 1, "size": 1, "price": 1.0, "voided": True}]
    t = journal.group_fills(journal.fills_from_projectx(raw))
    assert len(t) == 1 and t[0]["fees"] == pytest.approx(5.6)
    r = journal.analyze(t[0], bars(), CFG)
    assert r["pnl_usd"] == pytest.approx(3 * 20 * 2 - 5.6)


def test_edge_summary_verdicts():
    def df(maes):
        return pd.DataFrame({"status": "closed", "pnl_pts": 10.0, "mae_pts": maes})
    few = journal.edge_summary(df([3.0, 4.0]), CFG, 27500)
    assert "need 10+" in few["verdict"] and few["median"] == 3.5
    good = journal.edge_summary(df([3.0, 4, 5, 6, 4, 3, 5, 2, 6, 4, 5, 3]), CFG, 27500)
    assert "Clearly lower" in good["verdict"]
    rng = np.random.default_rng(1)
    bad = journal.edge_summary(df(list(rng.uniform(5, 40, 30))), CFG, 27500)
    assert "Not clearly lower" in bad["verdict"] and "vs 14.9 random" in bad["verdict"]
    assert journal.edge_summary(df([1.0]), CFG, 13750)["baseline_median"] == pytest.approx(7.45)


def test_manual_json_roundtrip_and_csv():
    m = journal.ManualTrade("long", ts("2025-10-15 10:00"), 100.0, None, None, 1, setup="B")
    assert journal.ManualTrade.from_json(m.to_json()) == m
    out = journal.to_csv(journal.build([journal.manual_to_dict(m)], bars(), CFG, now=ts("2025-10-15 10:09")))
    assert out.startswith(b"id,status,side")
