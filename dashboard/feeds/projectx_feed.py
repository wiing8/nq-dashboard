"""ProjectXFeed: TopstepX / ProjectX Gateway live data. READ-ONLY.

Flow: auth (API key -> JWT) -> front-month contract lookup -> 5-day 1m history
backfill (REST) -> market hub (trades, quotes) -> user hub (account, positions,
fills). Reconnects re-subscribe and backfill any missed minutes over REST.

Endpoint and event names follow the ProjectX Gateway API as implemented by the
official `project-x-py` SDK (v4.4): POST /api/Auth/loginKey, /api/Auth/validate,
/api/Contract/search, /api/History/retrieveBars, /api/Account/search,
/api/Position/searchOpen, /api/Trade/search; hubs /hubs/market
(SubscribeContractTrades/Quotes -> GatewayTrade/GatewayQuote) and /hubs/user
(SubscribeAccounts/Positions/Trades -> GatewayUserAccount/Position/Trade).
Check https://gateway.docs.projectx.com before relying on it; URLs live in
config.yaml.

This module deliberately has no order, position-close or modify calls.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import pandas as pd

from .base import ConnStatus, Feed, OnClock, OnTick, Tick, in_maintenance

log = logging.getLogger(__name__)
ET = "America/New_York"
MONTHS = "FGHJKMNQUVXZ"
TOKEN_REFRESH_S = 20 * 3600          # JWT lasts ~24h
STALE_TICK_S = 30


class ProjectXError(RuntimeError):
    pass


# ---------------------------------------------------------------- REST
class ProjectXClient:
    def __init__(self, api_url: str, username: str, api_key: str, session=None, timeout: float = 15):
        import requests
        self.base = api_url.rstrip("/") + ("" if api_url.rstrip("/").endswith("/api") else "/api")
        self.username, self.api_key = username, api_key
        self.http = session or requests.Session()
        self.timeout = timeout
        self.token: str | None = None
        self.token_at = 0.0

    def _post(self, path: str, payload: dict, auth: bool = True) -> dict:
        headers = {"Content-Type": "application/json", "accept": "text/plain"}
        if auth:
            if not self.token:
                self.login()
            headers["Authorization"] = f"Bearer {self.token}"
        r = self.http.post(self.base + path, json=payload, headers=headers, timeout=self.timeout)
        if getattr(r, "status_code", 200) == 401 and auth:
            self.login()
            headers["Authorization"] = f"Bearer {self.token}"
            r = self.http.post(self.base + path, json=payload, headers=headers, timeout=self.timeout)
        if getattr(r, "status_code", 200) >= 400:
            raise ProjectXError(f"{path}: HTTP {r.status_code}")
        data = r.json()
        if isinstance(data, dict) and data.get("success") is False:
            raise ProjectXError(f"{path}: error {data.get('errorCode')} {data.get('errorMessage')}")
        return data

    def login(self) -> str:
        if not self.username or not self.api_key:
            raise ProjectXError("PROJECT_X_USERNAME / PROJECT_X_API_KEY missing (put them in .env)")
        d = self._post("/Auth/loginKey", {"userName": self.username, "apiKey": self.api_key}, auth=False)
        self.token, self.token_at = d["token"], time.time()
        return self.token

    def refresh(self) -> str:
        """Extend the session; falls back to a fresh login."""
        try:
            d = self._post("/Auth/validate", {})
            if d.get("newToken"):
                self.token = d["newToken"]
            self.token_at = time.time()
        except ProjectXError:
            self.login()
        return self.token

    def search_contracts(self, text: str, live: bool = False) -> list[dict]:
        return self._post("/Contract/search", {"searchText": text, "live": live}).get("contracts", []) or []

    def front_month(self, symbol: str, live: bool = False) -> dict:
        """Active contract for the root (e.g. NQ -> NQZ5), never a stitched series."""
        pat = re.compile(rf"^{re.escape(symbol)}[{MONTHS}]\d{{1,2}}$")
        cands = [c for c in self.search_contracts(symbol, live) if pat.match(str(c.get("name", "")))]
        if not cands:
            raise ProjectXError(f"no {symbol} contract found")
        active = [c for c in cands if c.get("activeContract")]
        return (active or cands)[0]

    def bars(self, contract_id: str, start: pd.Timestamp, end: pd.Timestamp, live: bool = False,
             limit: int = 20000) -> pd.DataFrame:
        """Closed 1m bars in [start, end), paging backwards from end."""
        frames, page_end = [], end
        for _ in range(20):
            d = self._post("/History/retrieveBars", {
                "contractId": contract_id, "live": live,
                "startTime": start.tz_convert("UTC").isoformat(), "endTime": page_end.tz_convert("UTC").isoformat(),
                "unit": 2, "unitNumber": 1, "limit": limit, "includePartialBar": False})
            rows = d.get("bars") or []
            if not rows:
                break
            f = pd.DataFrame(rows).rename(columns={"t": "ts", "o": "open", "h": "high", "l": "low", "c": "close",
                                                   "v": "volume"})
            f["ts"] = pd.to_datetime(f["ts"], utc=True).dt.tz_convert(ET)
            frames.append(f)
            earliest = f["ts"].min()
            if len(f) < limit or earliest <= start:
                break
            page_end = earliest
        if not frames:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"],
                                index=pd.DatetimeIndex([], tz=ET, name="ts"))
        df = pd.concat(frames).drop_duplicates("ts").set_index("ts").sort_index()
        df.index = df.index.as_unit("ns")
        df = df[(df.index >= start) & (df.index < end)]
        df["volume"] = df["volume"].fillna(0).astype("int64")
        return df[["open", "high", "low", "close", "volume"]].astype({"open": float, "high": float, "low": float,
                                                                      "close": float})

    def accounts(self) -> list[dict]:
        return self._post("/Account/search", {"onlyActiveAccounts": True}).get("accounts", []) or []

    def open_positions(self, account_id: int) -> list[dict]:
        return self._post("/Position/searchOpen", {"accountId": account_id}).get("positions", []) or []

    def trades(self, account_id: int, start: pd.Timestamp, end: pd.Timestamp | None = None) -> list[dict]:
        p = {"accountId": account_id, "startTimestamp": start.tz_convert("UTC").isoformat()}
        if end is not None:
            p["endTimestamp"] = end.tz_convert("UTC").isoformat()
        return self._post("/Trade/search", p).get("trades", []) or []


# ---------------------------------------------------------------- account state from the user hub
@dataclass
class AccountBook:
    """Day P&L = realized (closing fills since 18:00 ET, net of fees) + unrealized (open position)."""
    point_value: float
    contract_id: str | None = None
    account: dict = field(default_factory=dict)
    fills: dict = field(default_factory=dict)          # id -> trade dict
    position: dict | None = None                       # {size, averagePrice, type}
    day_start: pd.Timestamp | None = None

    def on_trade(self, t: dict) -> None:
        if t.get("voided"):
            self.fills.pop(t.get("id"), None)
            return
        ts = _parse_ts(t.get("creationTimestamp"))
        if self.day_start is not None and ts is not None and ts < self.day_start:
            return
        self.fills[t.get("id")] = {**t, "ts": ts}

    def on_position(self, p: dict) -> None:
        if self.contract_id and p.get("contractId") not in (None, self.contract_id):
            return
        self.position = p if p.get("size") else None

    def realized(self) -> float:
        return sum((f.get("profitAndLoss") or 0.0) - (f.get("fees") or 0.0) - (f.get("commissions") or 0.0)
                   for f in self.fills.values())

    def unrealized(self, last: float | None) -> float:
        p = self.position
        if not p or last is None:
            return 0.0
        sign = 1 if p.get("type") == 1 else -1                      # 1 = long, 2 = short
        return (last - float(p["averagePrice"])) * sign * float(p["size"]) * self.point_value

    def losses(self) -> int:
        return sum(1 for f in self.fills.values() if (f.get("profitAndLoss") or 0) < 0)

    def snapshot(self, last: float | None) -> dict:
        r, u = self.realized(), self.unrealized(last)
        return {"pnl": r + u, "realized": r, "unrealized": u, "losses": self.losses(),
                "position": self.position, "balance": self.account.get("balance"),
                "fills": sorted(self.fills.values(), key=lambda f: f["ts"] or pd.Timestamp(0, tz="UTC"))}


def _parse_ts(s) -> pd.Timestamp | None:
    if s is None:
        return None
    t = pd.Timestamp(s)
    return (t.tz_localize("UTC") if t.tz is None else t).tz_convert(ET)


def _items(arg) -> list[dict]:
    """Hub payloads arrive as dict, list of dicts, or {'action','data'} envelopes."""
    if isinstance(arg, list):
        out = []
        for a in arg:
            out += _items(a)
        return out
    if isinstance(arg, dict):
        return [arg["data"]] if "data" in arg and isinstance(arg["data"], dict) else [arg]
    return []


# ---------------------------------------------------------------- hubs
def default_hub_factory(url: str, token_fn: Callable[[], str]):
    from signalrcore.hub_connection_builder import HubConnectionBuilder
    ws = re.sub(r"^http", "ws", url)
    return (HubConnectionBuilder()
            .with_url(f"{ws}?access_token={token_fn()}",
                      options={"skip_negotiation": True, "access_token_factory": token_fn})
            .with_automatic_reconnect({"type": "interval", "keep_alive_interval": 10,
                                       "intervals": [1, 2, 5, 10, 20, 30, 60]})
            .build())


class ProjectXFeed(Feed):
    mode = "live"

    def __init__(self, cfg: dict, client: ProjectXClient | None = None, hub_factory=default_hub_factory,
                 clock: Callable[[], pd.Timestamp] | None = None):
        super().__init__()
        px = cfg.get("projectx", {})
        self.cfg = cfg
        self.symbol = cfg.get("account", {}).get("instrument") or cfg["instrument"]["symbol"]
        self.live_contracts = bool(px.get("live_contracts", False))
        self.market_url, self.user_url = px["market_hub"], px["user_hub"]
        self.account_name = px.get("account_name")
        self.client = client or ProjectXClient(px["api_url"], os.environ.get("PROJECT_X_USERNAME", ""),
                                               os.environ.get("PROJECT_X_API_KEY", ""))
        self.hub_factory = hub_factory
        self._clock = clock or (lambda: pd.Timestamp.now(tz=ET))
        self.contract: dict | None = None
        self.account_id: int | None = None
        pv = float(cfg["instrument"]["point_value"][self.symbol])
        self.book = AccountBook(point_value=pv)
        self.last_price: float | None = None
        self.last_tick_wall: float | None = None
        self.market = self.user = None
        self._on_tick: OnTick | None = None
        self._on_gap: Callable[[pd.DataFrame], None] | None = None
        self._last_bar_ts: pd.Timestamp | None = None
        self._connected = {"market": False, "user": False}
        self.status = ConnStatus("red", "connecting…", self.now())

    # ---------------------------------------------------------- setup
    def now(self) -> pd.Timestamp:
        return self._clock()

    def connect(self) -> None:
        self.client.login()
        self.contract = self.client.front_month(self.symbol, self.live_contracts)
        self.book.contract_id = self.contract["id"]
        accts = self.client.accounts()
        if self.account_name:
            accts = [a for a in accts if a.get("name") == self.account_name] or accts
        if accts:
            a = accts[0]
            self.account_id, self.book.account = a["id"], a
        self.status = ConnStatus("amber", f"authenticated · {self.contract.get('name')}", self.now())

    def backfill(self, days: int) -> pd.DataFrame:
        if self.contract is None:
            self.connect()
        now = self.now()
        end = now.floor("min")                       # the forming minute is excluded
        start = end - pd.Timedelta(days=days + 4)    # weekends/holidays
        df = self.client.bars(self.contract["id"], start, end, self.live_contracts)
        df = df[[not in_maintenance(t) for t in df.index]]
        if not df.empty:
            td = (df.index + pd.Timedelta(hours=6)).normalize()
            keep = td.unique()[-days:]
            df = df[td.isin(keep)]
            self._last_bar_ts = df.index[-1]
        self._seed_account(now)
        return df

    def _seed_account(self, now: pd.Timestamp) -> None:
        if self.account_id is None:
            return
        day0 = ((now + pd.Timedelta(hours=6)).normalize() - pd.Timedelta(hours=6))
        self.book.day_start = day0
        for t in self.client.trades(self.account_id, day0):
            self.book.on_trade(t)
        for p in self.client.open_positions(self.account_id):
            self.book.on_position(p)

    # ---------------------------------------------------------- streaming
    def run(self, on_tick: OnTick, on_clock: OnClock, on_gap: Callable[[pd.DataFrame], None] | None = None) -> None:
        self._on_tick, self._on_gap = on_tick, on_gap
        self._start_hubs()
        last_refresh = time.time()
        while not self.stopped:
            now = self.now()
            on_clock(now)
            self._update_status(now)
            if time.time() - last_refresh > TOKEN_REFRESH_S:
                self.client.refresh()
                self._restart_hubs()
                last_refresh = time.time()
            time.sleep(0.25)
        self._stop_hubs()
        self.status = ConnStatus("red", "stopped", self.now())

    def _start_hubs(self) -> None:
        tok = lambda: self.client.token
        self.market = self.hub_factory(self.market_url, tok)
        self.market.on_open(lambda: self._on_open("market"))
        self.market.on_reconnect(lambda: self._on_open("market", reconnect=True))
        self.market.on_close(lambda: self._on_close("market"))
        self.market.on_error(lambda e: self._on_close("market", e))
        self.market.on("GatewayTrade", self._on_market_trade)
        self.market.on("GatewayQuote", self._on_quote)
        self.market.start()
        if self.account_id is not None:
            self.user = self.hub_factory(self.user_url, tok)
            self.user.on_open(lambda: self._on_open("user"))
            self.user.on_reconnect(lambda: self._on_open("user", reconnect=True))
            self.user.on_close(lambda: self._on_close("user"))
            self.user.on_error(lambda e: self._on_close("user", e))
            self.user.on("GatewayUserTrade", lambda *a: [self.book.on_trade(t) for x in a for t in _items(x)])
            self.user.on("GatewayUserPosition", lambda *a: [self.book.on_position(p) for x in a for p in _items(x)])
            self.user.on("GatewayUserAccount", lambda *a: [self.book.account.update(d) for x in a for d in _items(x)
                                                           if d.get("id") == self.account_id])
            self.user.start()

    def _stop_hubs(self) -> None:
        for h in (self.market, self.user):
            try:
                if h is not None:
                    h.stop()
            except Exception:
                pass

    def _restart_hubs(self) -> None:
        self._stop_hubs()
        self._start_hubs()

    def _on_open(self, hub: str, reconnect: bool = False) -> None:
        self._connected[hub] = True
        cid = self.contract["id"]
        if hub == "market":
            self.market.send("SubscribeContractTrades", [cid])
            self.market.send("SubscribeContractQuotes", [cid])
            if reconnect:
                self._fill_gap()
        else:
            self.user.send("SubscribeAccounts", [])
            self.user.send("SubscribePositions", [self.account_id])
            self.user.send("SubscribeTrades", [self.account_id])
            if reconnect:
                self._seed_account(self.now())

    def _on_close(self, hub: str, err: Any = None) -> None:
        self._connected[hub] = False
        if err is not None:
            log.warning("%s hub error: %s", hub, err)

    def _fill_gap(self) -> None:
        """After a reconnect, fetch closed minutes missed while disconnected."""
        if self._on_gap is None or self._last_bar_ts is None:
            return
        end = self.now().floor("min")
        start = self._last_bar_ts + pd.Timedelta(minutes=1)
        if end > start:
            try:
                df = self.client.bars(self.contract["id"], start, end, self.live_contracts)
                if not df.empty:
                    self._on_gap(df)
            except ProjectXError as e:
                log.warning("gap backfill failed: %s", e)

    def note_bar(self, ts: pd.Timestamp) -> None:
        """Runner tells the feed which minute closed last (for gap backfill)."""
        self._last_bar_ts = ts

    def _on_market_trade(self, *args) -> None:
        # GatewayTrade(contractId, [ {symbolId, price, timestamp, type, volume}, ... ])
        payload = args[1] if len(args) > 1 else (args[0] if args else [])
        if len(args) == 1 and isinstance(args[0], list) and len(args[0]) == 2 and isinstance(args[0][0], str):
            payload = args[0][1]
        for t in _items(payload):
            if t.get("price") is None:
                continue
            ts = _parse_ts(t.get("timestamp")) or self.now()
            tick = Tick(ts, float(t["price"]), int(t.get("volume") or 0))
            self.last_price, self.last_tick_wall = tick.price, time.time()
            if self._on_tick:
                self._on_tick(tick)

    def _on_quote(self, *args) -> None:
        payload = args[1] if len(args) > 1 else (args[0] if args else {})
        for q in _items(payload):
            if q.get("lastPrice") is not None and self.last_price is None:
                self.last_price = float(q["lastPrice"])

    def _update_status(self, now: pd.Timestamp) -> None:
        name = self.contract.get("name") if self.contract else self.symbol
        if not self._connected["market"]:
            self.status = ConnStatus("red", f"market hub disconnected · {name}", now)
            return
        stale = self.last_tick_wall is None or time.time() - self.last_tick_wall > STALE_TICK_S
        if stale and not in_maintenance(now) and now.weekday() < 5:
            self.status = ConnStatus("amber", f"connected, no trades > {STALE_TICK_S}s · {name}", now)
        elif self.user is not None and not self._connected["user"]:
            self.status = ConnStatus("amber", f"live {name} · user hub down (P&L stale)", now)
        else:
            self.status = ConnStatus("green", f"live {name}", now)

    # ---------------------------------------------------------- account for the UI
    def account_snapshot(self) -> dict:
        return self.book.snapshot(self.last_price)
