"""Spec test 6: each planner checklist rule has a passing and a failing case."""
import pandas as pd
import pytest

from dashboard.config import load_config
from dashboard.planner import AMBER, GREEN, RED, Context, Plan, evaluate
from helpers import ts

CFG = load_config()


def ctx(**kw):
    base = dict(now=ts("2025-10-15 10:15"), price=25000.0, regime="TREND_UP", levels=[], stop_floor=8.0,
                sweep_p75=9.4, news_locked=False, pnl=0.0, room_usd=500.0)
    base.update(kw)
    return Context(**base)


def lvl(price, side, swept=False, name="L"):
    return dict(name=name, kind="session", price=price, side=side, swept=swept)


GOOD = Plan("long", 25000.0, 24990.0, 25025.0, setup="A")   # 10-pt stop, 25-pt target, 2.5R


def check(res, name):
    return next(c for c in res["checks"] if c["check"] == name)["level"]


@pytest.mark.parametrize("name, good, bad", [
    ("Regime allows setup", (GOOD, ctx()), (GOOD, ctx(regime="CHOP"))),
    ("Time window", (GOOD, ctx()), (GOOD, ctx(now=ts("2025-10-15 12:00")))),
    ("Stop outside noise", (GOOD, ctx()), (GOOD, ctx(stop_floor=15.0))),
    ("Stop beyond structure", (GOOD, ctx(levels=[lvl(24995.0, "low", swept=True)])),
                              (GOOD, ctx(levels=[lvl(24990.25, "low")]))),
    ("R", (GOOD, ctx()), (Plan("long", 25000.0, 24990.0, 25015.0, "A"), ctx())),
    ("Room to target", (GOOD, ctx(levels=[lvl(25030.0, "high")])),
                       (GOOD, ctx(levels=[lvl(25012.0, "high", name="PDH")]))),
    ("Account survives", (GOOD, ctx()), (GOOD, ctx(room_usd=300.0))),
    ("Size fits", (Plan("long", 25000.0, 24995.0, 25015.0, "A"), ctx(stop_floor=4)), (GOOD, ctx())),
    ("Pass odds", (GOOD, ctx()), (GOOD, ctx(room_usd=0.0))),
    ("Chase check", (Plan("long", 25000.0, 24990.0, 25025.0, "D", order="limit"), ctx(price=25003.0)),
                    (Plan("long", 25000.0, 24990.0, 25025.0, "D", order="limit"), ctx(price=25006.0))),
])
def test_rule_pass_and_fail(name, good, bad):
    assert check(evaluate(*good, CFG), name) == GREEN
    assert check(evaluate(*bad, CFG), name) in (RED, AMBER)


def test_more_cases():
    # news lockout and after 15:30 are red
    assert check(evaluate(GOOD, ctx(news_locked=True), CFG), "Time window") == RED
    assert check(evaluate(GOOD, ctx(now=ts("2025-10-15 15:45")), CFG), "Time window") == RED
    # stop beyond an unswept level but within p75 overshoot -> amber with the warning text
    r = evaluate(GOOD, ctx(levels=[lvl(24995.0, "low")]), CFG)
    c = next(c for c in r["checks"] if c["check"] == "Stop beyond structure")
    assert c["level"] == AMBER and "p75 sweep overshoot" in c["msg"]
    # one-shot needs 3.3R
    assert check(evaluate(Plan("long", 25000, 24990, 25025, "A", one_shot=True), ctx(), CFG), "R") == RED
    # room-to-target names the first level in the way
    r = evaluate(GOOD, ctx(levels=[lvl(25020.0, "high", name="EQH"), lvl(25012.0, "high", name="PDH")]), CFG)
    assert "PDH 25,012.00" in next(c for c in r["checks"] if c["check"] == "Room to target")["msg"]
    # money math at 2 NQ, cost 0.5
    assert r["risk_usd"] == pytest.approx(10.5 * 40) and r["reward_usd"] == pytest.approx(24.5 * 40)
    # short side mirror
    s = evaluate(Plan("short", 25000, 25010, 24975, "A"), ctx(regime="TREND_DOWN"), CFG)
    assert check(s, "R") == GREEN and check(s, "Regime allows setup") == GREEN
    assert "error" in evaluate(Plan("long", 25000, 25010, 25030), ctx(), CFG)
