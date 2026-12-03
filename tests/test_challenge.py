"""Spec test 5: pass-odds DP matches §6.4 within ±0.01; account rules."""
import pytest

from dashboard.challenge import account_state, pass_odds
from dashboard.config import load_config


def test_dp_expected_values():
    assert pass_odds(0, 500, 1500, 40, 10, 20) == pytest.approx(0.19, abs=0.01)
    assert pass_odds(0, 500, 1500, 40, 250 / 40 - 0.5, 20) == pytest.approx(0.13, abs=0.01)


def test_edge_raises_odds_about_7_8_per_5pp():
    base = pass_odds(0, 500, 1500, 40, 10, 20)
    plus5 = pass_odds(0, 500, 1500, 40, 10, 20, edge=0.05)
    assert 0.05 < plus5 - base < 0.10


def test_account_room_and_day_over():
    cfg = load_config()
    a = account_state(cfg, pnl=0, stop_floor=20)
    assert a["room_usd"] == 500 and a["room_pts"] == pytest.approx(12.5) and a["inside_noise"]
    assert a["pass_odds"] == pytest.approx(0.19, abs=0.01) and not a["day_over"]
    a = account_state(cfg, pnl=-120, stop_floor=5)             # room 380 < (10+0.5)*40 = 420
    assert a["day_over"] and not a["inside_noise"]
    assert account_state(cfg, pnl=0, losses=2)["day_over"]


def test_trailing_floor():
    cfg = load_config(); cfg["account"]["trailing"] = True
    a = account_state(cfg, pnl=200, peak_pnl=600)
    assert a["room_usd"] == 100                                 # 500 - (600 - 200)
