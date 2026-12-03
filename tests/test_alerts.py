import pandas as pd
import pytest

from dashboard.alerts import AlertManager, beep_wav
from dashboard.config import load_config
from dashboard.engine import State
from helpers import ts


def frame(t, low=100.0, high=101.0):
    return pd.DataFrame({"open": 100.5, "high": high, "low": low, "close": 100.5}, index=[ts(t)])


def sig(tf, order, t="2025-10-15 10:00", side="long", entry=100.0):
    k = ts(t) + pd.Timedelta(minutes=5 if tf == "5m" else 1)
    return dict(tf=tf, time=ts(t), known_at=k, setup="D" if order == "limit" else "B", side=side, order=order,
                entry=entry, stop=95.0, target=110.0, planned_r=2.0, location="x", trigger="y")


def st(t, **kw):
    base = dict(ts=ts(t), frame_1m=frame(t), regime_5m="RANGE", levels=(), new_signals=())
    base.update(kw)
    return State(**base)


def test_setup_alerts_5m_only_and_once():
    am = AlertManager(load_config())
    out = am.on_state(st("2025-10-15 10:04", new_signals=(sig("1m", "market", "2025-10-15 10:04"),
                                                          sig("5m", "market"))))
    assert [a.msg.split()[0] for a in out] == ["FIRED"] and "5m B" in out[0].msg
    assert am.on_state(st("2025-10-15 10:04", new_signals=(sig("5m", "market"),))) == []   # once


def test_armed_then_filled():
    am = AlertManager(load_config())
    a = am.on_state(st("2025-10-15 10:04", new_signals=(sig("5m", "limit"),),
                       frame_1m=frame("2025-10-15 10:04", low=101.0, high=103.0)))
    assert a[0].msg.startswith("ARMED")
    assert am.on_state(st("2025-10-15 10:05", frame_1m=frame("2025-10-15 10:05", low=100.5))) == []
    b = am.on_state(st("2025-10-15 10:06", frame_1m=frame("2025-10-15 10:06", low=99.75)))
    assert b[0].msg.startswith("FIRED (limit filled)")


def test_sweep_regime_news_room():
    am = AlertManager(load_config())
    lv = lambda swept, key="pdh": ({"key": key, "name": "PDH", "price": 25000.0, "swept": swept, "born_at": None},)
    am.on_state(st("2025-10-15 10:00", levels=lv(False) + ({"key": "swing_high", "name": "s", "price": 1.0,
                                                              "swept": False},)))
    out = am.on_state(st("2025-10-15 10:01", regime_5m="TREND_UP",
                         levels=lv(True) + ({"key": "swing_high", "name": "s", "price": 1.0, "swept": True},)))
    kinds = sorted(a.kind for a in out)
    assert kinds == ["regime", "sweep"]                 # swing highs are not key levels
    nw = {"alert_due": True, "next": ts("2025-10-15 10:30"), "next_name": "CPI"}
    assert am.on_state(st("2025-10-15 10:23", news=nw, regime_5m="TREND_UP"))[0].kind == "news"
    assert am.on_state(st("2025-10-15 10:24", news=nw, regime_5m="TREND_UP")) == []
    acct = {"room_usd": 300.0}
    assert am.check_account(acct, ts("2025-10-15 10:25"), 420).kind == "room"
    assert am.check_account(acct, ts("2025-10-15 10:26"), 420) is None
    am.check_account({"room_usd": 500.0}, ts("2025-10-15 10:27"), 420)
    assert am.check_account(acct, ts("2025-10-15 10:28"), 420) is not None     # re-armed
    assert len(am.log) == 5


def test_beep_is_wav():
    assert beep_wav()[:4] == b"RIFF"
