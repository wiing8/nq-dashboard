"""Phase 3: ProjectXFeed against a fake REST server and fake hubs (no network)."""
import json

import pandas as pd
import pytest

from dashboard.config import load_config
from dashboard.feeds.projectx_feed import AccountBook, ProjectXClient, ProjectXError, ProjectXFeed
from dashboard.runner import Runner
from helpers import ts

NOW = ts("2025-10-15 10:00:30")


class Resp:
    def __init__(self, data, code=200):
        self._d, self.status_code = data, code

    def json(self):
        return self._d


class FakeHTTP:
    """Serves 1m bars from the replay parquet, so backfill is realistic."""
    def __init__(self, bars):
        self.bars, self.calls = bars, []

    def post(self, url, json=None, headers=None, timeout=None):
        path = url[url.index("/api/") + 4:]
        self.calls.append((path, json, headers))
        if path == "/Auth/loginKey":
            return Resp({"success": True, "token": "jwt1"})
        if path == "/Contract/search":
            return Resp({"success": True, "contracts": [
                {"id": "CON.F.US.ENQ.H26", "name": "NQH6", "activeContract": False},
                {"id": "CON.F.US.ENQ.Z25", "name": "NQZ5", "activeContract": True},
                {"id": "CON.F.US.MNQ.Z25", "name": "MNQZ5", "activeContract": True}]})
        if path == "/History/retrieveBars":
            s = pd.Timestamp(json["startTime"]).tz_convert("America/New_York")
            e = pd.Timestamp(json["endTime"]).tz_convert("America/New_York")
            b = self.bars[(self.bars.index >= s) & (self.bars.index < e)].tail(json["limit"])
            rows = [{"t": t.tz_convert("UTC").isoformat(), "o": r.open, "h": r.high, "l": r.low, "c": r.close,
                     "v": int(r.volume)} for t, r in b.iterrows()][::-1]     # API returns newest first
            return Resp({"success": True, "bars": rows})
        if path == "/Account/search":
            return Resp({"success": True, "accounts": [{"id": 7, "name": "50KTC", "balance": 50000, "canTrade": True}]})
        if path == "/Trade/search":
            return Resp({"success": True, "trades": [
                {"id": 1, "creationTimestamp": "2025-10-15T13:40:00Z", "price": 25000, "profitAndLoss": None,
                 "fees": 2.8, "side": 0, "size": 2},
                {"id": 2, "creationTimestamp": "2025-10-15T13:45:00Z", "price": 24990, "profitAndLoss": -400.0,
                 "fees": 2.8, "side": 1, "size": 2}]})
        if path == "/Position/searchOpen":
            return Resp({"success": True, "positions": []})
        if path == "/Auth/validate":
            return Resp({"success": True, "newToken": "jwt2"})
        return Resp({"success": False, "errorCode": 99, "errorMessage": "unexpected " + path})


class FakeHub:
    def __init__(self, url, token_fn):
        self.url, self.handlers, self.sent, self.cb = url, {}, [], {}

    def on_open(self, f): self.cb["open"] = f
    def on_reconnect(self, f): self.cb["reconnect"] = f
    def on_close(self, f): self.cb["close"] = f
    def on_error(self, f): self.cb["error"] = f
    def on(self, ev, f): self.handlers[ev] = f
    def send(self, m, args): self.sent.append((m, args))
    def start(self): self.cb["open"]()
    def stop(self): pass


@pytest.fixture
def setup():
    from dashboard.feeds.replay_feed import load_bars
    from helpers import PARQUET
    if not PARQUET.exists():
        pytest.skip("no parquet")
    bars = load_bars(PARQUET).loc["2025-10-05":"2025-10-15 10:30"]
    http = FakeHTTP(bars)
    cfg = load_config()
    client = ProjectXClient("https://api.example.test", "u", "k", session=http)
    hubs = []
    clock = {"now": NOW}
    feed = ProjectXFeed(cfg, client=client, hub_factory=lambda u, t: hubs.append(FakeHub(u, t)) or hubs[-1],
                        clock=lambda: clock["now"])
    return cfg, http, feed, hubs, clock, bars


def test_auth_contract_and_backfill(setup):
    cfg, http, feed, hubs, clock, bars = setup
    df = feed.backfill(5)
    assert feed.contract["name"] == "NQZ5" and feed.account_id == 7
    assert http.calls[0][1] == {"userName": "u", "apiKey": "k"}
    assert all(c[2]["Authorization"] == "Bearer jwt1" for c in http.calls[1:])
    assert df.index[-1] == ts("2025-10-15 09:59")          # forming 10:00 excluded
    assert (df.index + pd.Timedelta(hours=6)).normalize().nunique() == 5
    assert not any(df.index.hour == 17)
    pd.testing.assert_frame_equal(df, bars.loc[df.index[0]:df.index[-1]], check_dtype=False, check_freq=False)
    a = feed.account_snapshot()
    assert a["realized"] == pytest.approx(-405.6) and a["losses"] == 1


def test_subscriptions_ticks_and_user_events(setup):
    cfg, http, feed, hubs, clock, bars = setup
    feed.backfill(5)
    ticks = []
    feed._on_tick = ticks.append
    feed._start_hubs()
    market, user = hubs
    assert ("SubscribeContractTrades", ["CON.F.US.ENQ.Z25"]) in market.sent
    assert ("SubscribePositions", [7]) in user.sent and ("SubscribeTrades", [7]) in user.sent
    market.handlers["GatewayTrade"]("CON.F.US.ENQ.Z25", [
        {"symbolId": "F.US.ENQ", "price": 25010.25, "timestamp": "2025-10-15T14:00:31.5+00:00", "type": 0, "volume": 3}])
    assert ticks[0].price == 25010.25 and ticks[0].size == 3 and ticks[0].ts == ts("2025-10-15 10:00:31.5")
    user.handlers["GatewayUserPosition"]({"contractId": "CON.F.US.ENQ.Z25", "type": 1, "size": 2, "averagePrice": 25000.0})
    a = feed.account_snapshot()
    assert a["unrealized"] == pytest.approx(10.25 * 2 * 20)
    user.handlers["GatewayUserTrade"]({"action": 0, "data": {"id": 3, "creationTimestamp": "2025-10-15T14:00:40Z",
                                                             "profitAndLoss": 300.0, "fees": 2.8}})
    assert feed.account_snapshot()["realized"] == pytest.approx(-405.6 + 297.2)


def test_status_indicator(setup):
    cfg, http, feed, hubs, clock, bars = setup
    feed.backfill(5)
    feed._start_hubs()
    feed._update_status(NOW)
    assert feed.status.level == "amber"                      # connected, no trades yet
    feed._on_market_trade("X", [{"price": 1.0, "timestamp": "2025-10-15T14:00:31Z", "volume": 1}])
    feed._update_status(NOW)
    assert feed.status.level == "green"
    hubs[0].cb["close"]()
    feed._update_status(NOW)
    assert feed.status.level == "red"


def test_reconnect_resubscribes_and_fills_gap(setup):
    cfg, http, feed, hubs, clock, bars = setup
    runner = Runner(cfg, feed, db_path=":memory:", news_events=[])
    hist = feed.backfill(5)
    runner.engine.backfill(hist)
    runner.builder.seed(hist.index[-1])
    feed._on_tick, feed._on_gap = runner._on_tick, runner._on_gap
    feed._start_hubs()
    market = hubs[0]
    market.cb["close"]()
    clock["now"] = ts("2025-10-15 10:06:10")                 # 6 minutes later
    n0 = len(market.sent)
    market.cb["reconnect"]()
    assert market.sent[n0][0] == "SubscribeContractTrades"
    assert runner.store.last_ts == ts("2025-10-15 10:05")    # 10:00..10:05 filled over REST
    assert runner.builder.last_closed == ts("2025-10-15 10:05")


def test_errors_and_401_relogin():
    class H(FakeHTTP):
        def __init__(self):
            super().__init__(None); self.n = 0
        def post(self, url, json=None, headers=None, timeout=None):
            if url.endswith("/Account/search"):
                self.n += 1
                if self.n == 1:
                    return Resp({}, 401)
            return super().post(url, json, headers, timeout)
    h = H()
    c = ProjectXClient("https://api.example.test/api", "u", "k", session=h)
    assert c.accounts()[0]["id"] == 7
    assert [p for p, *_ in h.calls].count("/Auth/loginKey") == 2
    with pytest.raises(ProjectXError):
        ProjectXClient("https://x", "", "", session=h).login()


def test_front_month_never_picks_micro_or_inactive():
    c = ProjectXClient("https://x", "u", "k", session=FakeHTTP(None))
    assert c.front_month("NQ")["name"] == "NQZ5"
    assert c.front_month("MNQ")["name"] == "MNQZ5"
