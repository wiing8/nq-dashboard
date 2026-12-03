# NQ Live Dashboard: build spec for Claude Code

> **To Claude Code:** this file is the full spec. Build the app it describes, in the phases at the bottom, and run the tests after each phase. Where the ProjectX API details below differ from the official docs, the docs win: check them before writing the live feed. **Never write code that places, modifies or cancels orders.** This dashboard is read-only and helps a human decide.

---

## 1. What this is

A live, single-screen dashboard for **NQ (and MNQ) futures** that does four things:

1. Says **what the market is doing**: regime, levels, setups. It never calls direction.
2. Says **whether a planned trade is sane**: is the stop outside noise, does the R clear, does the account survive it?
3. Tracks the **prop-account limits** in real time: room left to the max loss, pass odds for the day.
4. Logs every trade with **MAE/MFE**, so you can test whether the entries actually have an edge.

It runs on top of the existing `pattern_engine/` package (included in this kit) and the 1-minute noise research summarised in §9.

### Non-goals

- No order execution. It reads market data and account/position events only.
- No direction predictions. The output is regime + setup status, never "price will go up."

---

## 2. What's in this kit

```
nq-dashboard-kit/
├── README.md                  ← this spec
├── pattern_engine/            ← indicators, 32 candle patterns, levels, regime, setups A–D, backtest (25 tests)
│   ├── pattern_engine/*.py
│   ├── tests/test_engine.py
│   └── README.md
└── research/
    ├── noise_1m.py            ← 5-year NQ 1m noise study (source of the §9 numbers)
    ├── noise_results.txt
    ├── run_backtest.py        ← playbook backtest + one-day-challenge simulation
    └── results.txt
```

**Replay data** (public; clone separately, not bundled):
- `github.com/hindsight-finance/Silver-Bullet-AM-Session` → `nq_1m.parquet`: NQ 1m bars, Aug 2020 – Nov 2025, columns `DateTime_ET, Open, High, Low, Close, Volume`. Needs `pyarrow`.
- `github.com/sharifndlovu123/trading-ict` → `v1/ict_engine/news/us_calendar.csv`: US economic calendar (`ts` in UTC, `impact` = high/medium/low).

---

## 3. Stack

| Piece | Choice | Why |
| --- | --- | --- |
| Language | Python 3.12+ | `project-x-py` requires 3.12+ |
| UI | Streamlit + Plotly, auto-refresh with `st.fragment(run_every=...)` | Matches the existing NQ ICT dashboard |
| Live data | ProjectX Gateway API: REST for history, SignalR market hub for quotes/trades, user hub for positions/fills | The TopstepX feed already in use |
| SDK | `project-x-py` (async, `TradingSuite`), fallback to raw REST + `signalrcore` | Maintained; handles token refresh and reconnects |
| Storage | SQLite (`data/nq.db`) for bars, signals, trades; CSV export | No server needed |
| Config | `config.yaml` + `.env` for secrets | |
| Tests | pytest | |

**ProjectX notes (verify against the docs):**
- Auth: `POST https://api.topstepx.com/api/Auth/loginKey` with username + API key, which returns a JWT that's valid about 24h.
- Real-time: SignalR hubs `wss://rtc.topstepx.com/hubs/market` (quotes, trades, depth) and `/hubs/user` (accounts, orders, positions, trades).
- Docs: https://gateway.docs.projectx.com. SDK docs: https://project-x-py.readthedocs.io
- TopstepX API access is a separate paid subscription; the key is generated in TopstepX → Settings → API.
- If the account is at a different firm, its connection URLs differ. Put them in `config.yaml`, never hard-code them.

---

## 4. Architecture

```
            ┌────────────── feeds/ ──────────────┐
            │  ProjectXFeed (live)               │
            │  ReplayFeed (parquet/CSV, 1x-60x)  │──► BarBuilder (1m, closed bars) ──► BarStore (SQLite + ring buffer)
            └────────────────────────────────────┘                                        │
                                                                                          ▼
   config.yaml ──► Engine (runs on every 1m close) ─────────────────────────────────────────────────────
                    ├─ pattern_engine.analyze() on 1m and 5m (5m = resampled 1m)
                    ├─ pattern_engine.scan()   → setups A–D
                    ├─ noise.py                → live noise metrics + stop floor
                    ├─ levels_extra.py         → NY open, 9:00 hourly range, VWAP + bands, equal highs/lows
                    ├─ news.py                 → lockout windows
                    ├─ challenge.py            → account room, pass odds, day-over rules
                    └─ status.py               → status card (screenshot-protocol format)
                                    │
                                    ▼
                         State snapshot (one dict, atomic swap)
                                    │
            Streamlit UI ◄──────────┘   Alerts (sound/desktop)   Journal (fills → MAE/MFE)
```

Rules that apply everywhere:
- **Timezone:** everything in `America/New_York`. A trading day runs 18:00 → 17:00 ET, labelled by the date it ends on. Skip the 17:00–18:00 maintenance hour.
- **Signals use closed bars only.** The forming bar is drawn on the chart but never feeds the engine.
- **No lookahead.** There's a test for it (§8).
- **Instrument constants:** tick 0.25. NQ $20/pt ($5/tick). MNQ $2/pt. Handle quarterly rolls by picking the front-month contract ID at startup; don't stitch bars across contracts.

---

## 5. Repo layout to create

```
nq-dashboard/
├── app.py                     # Streamlit entry
├── config.yaml
├── .env.example               # PROJECT_X_USERNAME, PROJECT_X_API_KEY (never commit .env)
├── pattern_engine/            # copied from the kit, unchanged except where §6 says
├── dashboard/
│   ├── feeds/{base.py, projectx_feed.py, replay_feed.py}
│   ├── bars.py                # BarBuilder: trades/quotes → 1m OHLCV; backfill via REST history
│   ├── store.py               # SQLite + in-memory ring buffer (last 5 trading days of 1m)
│   ├── engine.py              # runs every module on each 1m close and publishes the State
│   ├── noise.py               # §6.2
│   ├── levels_extra.py        # §6.3
│   ├── challenge.py           # §6.4
│   ├── planner.py             # §6.5
│   ├── news.py                # §6.6
│   ├── alerts.py              # §6.7
│   ├── journal.py             # §6.8
│   └── ui/{chart.py, panels.py}
├── data/                      # nq.db, news CSV, replay files (gitignored)
└── tests/
```

---

## 6. Modules

### 6.1 Engine
- On every closed 1m bar: append it to the store, rebuild 5m by resampling the last 5 trading days, then run `analyze()` + `scan()` on **both** the 1m and 5m frames. Keep the work to ≤ ~3,000 bars per frame, so it finishes in under 300 ms.
- Publish one immutable `State` object (dataclass): last price, regime (1m and 5m), allowed setups, signals, levels, noise, challenge, status card, alerts.
- 1m regime thresholds are the same as 5m to start; make them configurable.

### 6.2 Noise (`noise.py`): the key new module
All distances are in points. Recompute on every bar.

| Metric | Definition |
| --- | --- |
| `avg_range_20` | Mean (high − low) of the last 20 closed 1m bars |
| `atr14_1m` | Wilder ATR(14) on 1m |
| `tr2_mean`, `tr2_sd` | Kase two-bar true range over the last 30 bars |
| `devstop_warn / 1 / 2.2 / 3.6` | `tr2_mean + k*tr2_sd` for k = 0, 1, 2.2, 3.6. Measured from entry for a new trade, from the highest high / lowest low for a trailing stop |
| `stop_floor` | `1.5 × avg_range_20`, the minimum sane stop. A trade with a smaller stop shows **"inside noise"** |
| `tod_ratio` | `avg_range_20` ÷ the baseline for this 30-min window (table below, scaled to the current price) |
| `sweep_overshoot_pXX` | Baseline overshoot percentiles × `tod_ratio` × (price ÷ 27,500) |
| `er10` | Kaufman efficiency ratio over 10 bars: abs(net change) ÷ sum of abs(changes). Low = choppy |

**Baseline table** from the 5-year study (last 12 months, scaled to price 27,500). Store it in `config.yaml` and scale by `price / 27500`:

| Window (ET) | Median 1m range | Kase warn (mean TR2) | DevStop 1 | DevStop 2.2 |
| --- | --- | --- | --- | --- |
| 09:30 | 25.3 | 42.6 | 69.3 | 101.4 |
| 10:00 | 20.8 | 37.2 | 71.1 | 111.7 |
| 10:30 | 17.5 | 30.7 | 55.5 | 85.3 |
| 11:00 | 15.2 | 27.5 | 51.9 | 81.3 |
| 11:30 | 14.0 | 25.5 | 45.0 | 68.3 |
| 12:00 | 12.9 | 23.7 | 42.6 | 65.4 |
| 12:30 | 11.8 | 22.6 | 41.3 | 63.8 |
| 13:00 | 12.0 | 23.9 | 56.6 | 95.7 |
| 13:30 | 11.6 | 23.1 | 47.4 | 76.6 |
| 14:00 | 11.9 | 22.9 | 43.5 | 68.1 |
| 14:30 | 11.0 | 22.0 | 42.2 | 66.5 |
| 15:00 | 11.3 | 22.3 | 42.1 | 65.7 |
| 15:30 | 14.1 | 26.9 | 49.8 | 77.2 |

Sweep overshoot baseline (a 15-bar 1m high/low taken out, then a close back inside within 3 bars): p50 4.3, p75 9.4, p90 17.9, p95 25.4, p99 47.4 pts.

### 6.3 Extra levels (`levels_extra.py`)
Add these to the `pattern_engine` levels (PDH/PDL, Asia, London, swings, FVGs, sweeps):
- NY midnight open, 09:30 open, the 09:00–10:00 hourly range (Silver Bullet reference)
- Session VWAP from 18:00 and RTH VWAP from 09:30, each with ±1/±2σ bands
- **Equal highs/lows:** two or more swing points within `max(2 ticks, 0.15 × atr14_1m)`, flagged as liquidity
- Opening range: the first 5 and first 15 minutes of RTH
- Every level carries `{price, kind, born_at, swept: bool, swept_at}`

### 6.4 Challenge / account (`challenge.py`)
Config defaults (the user's current one-day challenge):

```yaml
account:
  max_loss_usd: 500          # liquidation when day P&L <= -500
  day_target_usd: 1500
  trailing: false            # if true, the floor trails the intraday equity high
  contracts: 2
  instrument: NQ             # NQ = $20/pt, MNQ = $2/pt
  per_trade_stop_usd: 250    # planned risk per trade
  cost_pts_round_trip: 0.5   # slippage + commission
```

Show, live:
- Day P&L, from the user hub (realized + unrealized) or manual entry in replay mode
- **Room to liquidation**, in $ and in points at the current size. Show it red when room in points is less than `stop_floor`. Banner: "Next trade's real stop is X pts. Inside noise."
- **Pass odds for the rest of the day**, from the DP below, using the planned stop/target and win probability = `stop/(stop+target)` (no edge). A slider adds an assumed edge (+0 to +15 percentage points).
- **Day-over rules:** show a banner when room < 1 full planned stop, or after N losses (configurable, default 2).

```python
from functools import lru_cache

def pass_odds(pnl, max_loss, goal, pv, stop_pts, tgt_pts, cost=0.5, edge=0.0, trades_left=8):
    """P(reach +goal before -max_loss). Liquidation caps the effective stop."""
    @lru_cache(None)
    def f(p, n):
        room = max_loss + p
        if room <= 0: return 0.0
        if p >= goal: return 1.0
        if n == 0:    return 0.0
        s = min(stop_pts, room / pv - cost)
        if s <= 0.25: return 0.0
        pw = min(1.0, s / (s + tgt_pts) + edge)
        win, loss = (tgt_pts - cost) * pv, (s + cost) * pv
        return pw * f(round(p + win, 2), n - 1) + (1 - pw) * f(round(p - loss, 2), n - 1)
    return f(round(pnl, 2), trades_left)
```

Expected values with no edge, 2 NQ, $500/$1,500: 10-pt stop / 20-pt target ≈ 19%; $250 stop (5.75 pts) / 20-pt target ≈ 13%. Put these in a unit test.

### 6.5 Trade planner (`planner.py`): the main decision panel
Inputs: side, entry, stop, target. Either typed in, or one click on a signal or level to pre-fill it.

Output: $ risk, $ reward and R at the configured size, plus this checklist (green / amber / red):

| Check | Rule |
| --- | --- |
| Regime allows the setup | `ALLOWED_SETUPS[regime]` |
| Time window | Not 11:30–13:30 ET (lunch), not after 15:30, not in a news lockout |
| Stop outside noise | `stop_pts >= stop_floor` |
| Stop beyond structure | Past the sweep wick or the zone edge + 2 ticks. For a stop beyond an **unswept** level, warn: "within p75 sweep overshoot (≈X pts)" |
| R | ≥ 2.0 normal; ≥ 3.3 in one-shot mode |
| Room to target | No unswept opposing level between entry and target (the first one in the way gets named) |
| Account survives | `(stop_pts + cost) × pv × contracts ≤ room` |
| Size fits | `contracts = floor(per_trade_stop_usd / ((stop_pts + cost) × pv))`; warn if it's below the configured size |
| Pass odds | Pass odds after this trade, if it wins and if it loses |
| Chase check | For a limit-on-retest setup, if price is already more than 0.5R past the entry, show "missed: don't chase" |

### 6.6 News (`news.py`)
- Load the calendar CSV. High impact → lockout from −5 to +5 min; regime becomes `NEWS_LOCK`.
- Show a countdown to the next high-impact release, with an alert 2 minutes before.

### 6.7 Alerts (`alerts.py`)
Fire once per event and keep a log. Sound in the browser via `st.audio`; desktop notifications via `plyer` (optional).
- Setup `ARMED` / `FIRED`, from `scan()` on a 1m or 5m close
- A sweep of a key level (PDH/PDL, Asia, London, equal highs/lows, ORH/ORL)
- Regime change on 5m
- A news lockout starting in 2 minutes
- Room to liquidation below one stop

### 6.8 Journal + MAE/MFE (`journal.py`)
- Pull fills from the user hub (live) or take manual entry (replay). Group fills into trades.
- For each trade, from the 1m bars: MAE and MFE in points, time in trade, R planned vs realised, plus regime, setup, location, trigger, time window and rule breaks.
- **Edge panel:** histogram of the MAE of winning trades, against the random-entry baseline (median MAE before +20 pts = 14–15 pts; p75 ≈ 35). Text: "Your winners' median heat is X pts vs 14.9 random." If yours isn't clearly lower, the entries have no measurable edge yet.
- Export to CSV.

### 6.9 Status card (`status.py`, extending `pattern_engine.status.report`)
Always on screen, in this format:

```
Status:        NONE | WATCHING | ARMED | FIRED | INVALID
Regime:        RANGE (5m ADX 17, inside Keltner)   | 1m: TRANSITION
Bias:          bullish 1H; price in premium of today's range
Above:         PDH 27,612 (unswept) · EQH 27,508
Below:         5m FVG 27,540–27,552 · Asia low 27,385
Waiting for:   sweep of 27,508 + 1m close back inside + MSS
Invalidation:  5m close > 27,516
Noise:         stop floor 9.5 pts · 1m bars 0.8× normal for this window
Account:       room $500 (12.5 pts at 2 NQ) · pass odds 19%
Next:          WAIT
```

---

## 7. UI layout (one screen, dark theme)

```
┌──────────────────────────────────────────────┬──────────────────────────────┐
│ STATUS CARD (6.9)                            │ ACCOUNT (6.4)                │
├──────────────────────────────────────────────┤  P&L · room ($/pts) · odds   │
│ CHART: 1m (toggle 5m)                        │  day-over banner             │
│  candles + forming bar                       ├──────────────────────────────┤
│  EMA 8/21, VWAP ±1/2σ, Keltner (5m)          │ TRADE PLANNER (6.5)          │
│  levels (dashed when swept), FVG boxes       │  inputs + checklist          │
│  regime shading, signal stars                ├──────────────────────────────┤
│  noise band: entry ± stop_floor / DevStops   │ NOISE (6.2)                  │
│  news lockout shading                        │  stop floor, ToD ratio, ER   │
├──────────────────────────────────────────────┴──────────────────────────────┤
│ ALERT LOG │ SIGNALS TODAY │ JOURNAL / MAE EDGE PANEL (tabs)                 │
└─────────────────────────────────────────────────────────────────────────────┘
```
- Refresh every 1–2 s for price and the forming bar. Recompute the engine only on a 1m close.
- A connection indicator (green / amber / red), plus a "replay" badge in replay mode.

---

## 8. Tests and acceptance criteria

**Tests (pytest):**
1. All `pattern_engine` tests pass unchanged.
2. **No lookahead:** run the engine on replay data up to bar *k*, and on the full data. Every State field for bars ≤ *k* is identical.
3. BarBuilder: synthetic trade ticks → correct 1m OHLCV; handles the 17:00–18:00 gap, a session crossing midnight, and out-of-order ticks within 2 s.
4. Noise: `stop_floor` on a hand-built series; the baseline table loads and scales with price.
5. Challenge DP: matches the expected values in §6.4 within ±0.01.
6. Planner: each checklist rule has one passing and one failing case.
7. News lockout window boundaries.
8. ReplayFeed runs a full day of `nq_1m.parquet` at 60× with no errors and produces signals.

**Acceptance:**
- `streamlit run app.py --replay data/nq_1m.parquet --date 2025-10-15 --speed 30` plays a full day with all panels updating.
- Live mode connects, backfills 5 days of 1m bars, and shows a closed bar within 2 s of the minute rolling over.
- Every number on screen has a tooltip saying how it was computed.
- There is no order-placement code anywhere in the repo (grep check in CI).

---

## 9. Research findings to respect (from this project's analysis)

These drive the defaults. Don't "optimise" them away without new data.

1. **The 1m stop-vs-target odds follow a random walk.** On 5 years of NQ 1m, the chance a 20-pt target hits before the stop matches `stop/(stop+target)` within about 1 percentage point, at every stop size from 3 to 30 pts. Tight stops lose because of the math, not because of a hidden noise zone. **Edge can only come from the entry.**
2. **Winning trades usually go against you first.** Random entries that eventually made +20 pts went a median 14–15 pts against first (p75 ≈ 35). A 10-pt stop would have killed about 60% of them. That's what the MAE edge panel tests.
3. **Noise halves from the open to midday.** The median 1m bar is about 25 pts at 09:30 and about 11–12 pts after 12:00 (at 27,500). A 10-pt stop at the open is under half a bar.
4. **Candle patterns on their own are coin flips on NQ 5m** (44–56% over 58 days). Use them as triggers *at* a level, never as signals.
5. **Playbook backtest (5m, 58 days, 113 RTH trades):** +0.09R/trade, ±0.21R margin of error, i.e. statistically zero. Without the top 4 trades it's −0.20R. No proven edge yet. The journal's job is to find out on 1m.
6. **The one-day $500/$1,500 challenge with no edge passes about 19%** of the time at 2 NQ with a 10/20 bracket, and ~13% with a $250 stop. Every +5 percentage points of win rate adds about 7–8 points of pass odds.

---

## 10. Build phases (do them in order; run the tests after each)

1. **Replay core:** config, ReplayFeed, BarBuilder, store, engine wrapping `pattern_engine`, a basic chart + status card. Tests 1–3 and 8.
2. **Decision tools:** noise.py, levels_extra.py, challenge.py, planner.py, news.py, plus their UI panels. Tests 4–7.
3. **Live:** ProjectXFeed (auth → contract lookup → 5-day history backfill → market hub subscription → user hub for positions/fills), reconnect handling, the connection indicator. Read the official docs first. Keep secrets in `.env`.
4. **Alerts + journal:** alerts.py, journal.py with MAE/MFE, the edge panel, CSV export.
5. **Polish:** tooltips, dark theme, performance check (engine under 300 ms per bar), and a README for running it.

After phase 1, show the user a replay screenshot before moving on.
