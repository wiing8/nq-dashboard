# NQ Live Dashboard

A read-only, single-screen dashboard for NQ / MNQ futures, built on `pattern_engine/`.
It tells you what the market is doing (regime, levels, setups), whether a planned trade is sane
(noise, structure, R, account room), where you stand against prop-account limits, and logs every
trade with MAE/MFE so you can test whether your entries have an edge.

**It never places, modifies or cancels orders.** There is no order code in the repo; a test and CI
grep for it. It never calls direction either: the output is regime + setup status, not a forecast.

Full build spec: [SPEC.md](SPEC.md).

![replay](docs/replay.png)

## Install

Python 3.12+.

```bash
pip install -r requirements.txt
```

Replay data (public, not bundled):

- `nq_1m.parquet` from `github.com/hindsight-finance/Silver-Bullet-AM-Session` → `data/nq_1m.parquet`
- `us_calendar.csv` from `github.com/sharifndlovu123/trading-ict` (`v1/ict_engine/news/`) → `data/us_calendar.csv`

## Run: replay

```bash
streamlit run app.py -- --replay data/nq_1m.parquet --date 2025-10-15 --speed 30
```

- `--date` is the trading day (it runs 18:00 the evening before → 17:00, labelled by the end date).
- `--speed` 1–60×. `--start 09:25` starts mid-day; earlier bars are loaded instantly.
- `python app.py --replay …` works too. With `streamlit run`, the `--` before the script's
  arguments is required (Streamlit's CLI rejects unknown flags).
- Sidebar (`>>` top-left): chart 1m/5m, bars shown, which levels to draw, replay speed, pause, restart.
- In replay, enter day P&L / losses by hand under *Account inputs*, and log trades under
  *Log a replay trade*.

## Run: live (ProjectX / TopstepX)

1. TopstepX → Settings → API: subscribe and generate a key.
2. `cp .env.example .env`; fill `PROJECT_X_USERNAME` and `PROJECT_X_API_KEY`.
3. Check `projectx:` in `config.yaml`: hub/API URLs (other firms use other hosts), `account_name`
   if you have several accounts, `live_contracts` (try `true` if history comes back empty).
4. `streamlit run app.py -- --live`

Startup: login → front-month contract (e.g. NQZ5; never stitched across rolls) → 5 trading days of 1m
history → market hub (trades/quotes) + user hub (account, positions, fills). Day P&L = today's closed
P&L net of fees + the open position. The connection dot is green while trades flow, amber if
connected but quiet > 30 s or the user hub is down, red if disconnected (auto-retry with backoff;
missed minutes are back-filled over REST after a reconnect).

> The live feed was written from the official `project-x-py` SDK (v4.4) and tested against a fake
> server and fake hubs. It has not yet been run against the real API; if it misbehaves, the hub
> error text or one raw fill/position message is what's needed to fix it.

## Screen

| Area | What | How it's computed (also in each tooltip) |
| --- | --- | --- |
| Status card | Status, regime (5m primary, 1m), bias, levels above/below, what to wait for, invalidation, noise, account, next | `dashboard/status.py` |
| Chart | 1m (or 5m) candles + grey forming bar, EMA 8/21, 5m Keltner, session/RTH VWAP ±1/2σ, levels (dashed + ✓ = swept), FVG boxes, regime shading, signal stars, noise band (entry ± stop floor, DevStops), news lockouts | `dashboard/ui/chart.py` |
| Account | Day P&L, room to liquidation in $ and points, pass odds, day-over banners | `dashboard/challenge.py` |
| Trade planner | Prefill from a signal or level, then a green/amber/red checklist | `dashboard/planner.py` |
| Noise | Stop floor, ToD ratio vs the 5-year baseline, ATR, Kase DevStops, sweep overshoot, ER10 | `dashboard/noise.py` |
| Alert log | Setup ARMED/FIRED (5m closes only), key-level sweeps, 5m regime change, news in 2 min, room < 1 stop | `dashboard/alerts.py` |
| Journal | Trades with MAE/MFE, R, context, rule breaks; edge panel vs random baseline; CSV export | `dashboard/journal.py` |

## Architecture

```
child process ("nq-engine")                                         Streamlit process
 Feed (Replay | ProjectX) → BarBuilder (1m, closes at :00 + 2 s)        ProcRunner proxy
   → BarStore (SQLite + 5-day ring buffer)                               ├ State (per close)
   → Engine on each closed 1m bar:                         ─ queue →     ├ Live (250 ms): price, forming bar, status
       analyze()+scan() on 1m and closed 5m,                             └ Alerts
       noise, extra levels + swept flags, news                        UI fragments: 1 s chart/card, 2 s panels
   → immutable State → AlertManager                         ← queue ─  commands: speed, pause, stop, room check
```

- Signals use closed bars only; the forming bar is drawn but never fed to the engine. A test checks
  there is no lookahead (states up to bar *k* are identical whether or not later bars exist).
- Each close scans only the last 30 analysed bars (a full `scan()` costs ~400 ms); 5m is rebuilt
  only when a 5m bucket closes.
- Engine time per bar (2025-10-15 09:30–11:30): p50 ≈ 140 ms, p95 ≈ 250 ms headless, p95 ≈ 280 ms
  with the dashboard open. `engine.process: false` runs it in the Streamlit process instead
  (for debugging; it then slows to 600–800 ms while the UI renders).
- Everything is America/New_York; the 17:00–18:00 maintenance hour is skipped.

## Configuration (`config.yaml`)

`account` (max loss, target, contracts, instrument, planned stop/target, cost), `planner` (min R,
lunch, last entry, chase), `noise` (baseline table, sweep overshoot), `news` (lockout window),
`alerts` (setup timeframes, sound, desktop), `journal` (MAE baseline), `engine` (window sizes,
regime thresholds, process), `projectx` (URLs). Secrets only in `.env`.

## Tests

```bash
python -m pytest -m "not slow"   # ~40 s
python -m pytest                 # + full-day replay and the performance check (~4 min)
```

Covers: the 25 original `pattern_engine` tests, no lookahead, BarBuilder (maintenance gap, midnight,
out-of-order ticks), store, noise and baseline scaling, pass-odds DP (19% / 13%), every planner rule
pass/fail, news boundaries, full-day replay at 60×, ProjectX feed (auth, contract, backfill, hubs,
reconnect gap fill, status), alerts, journal (fill grouping, MAE/MFE, edge verdicts), the engine
process, engine performance, and the no-order-code grep.

## Known limits

- MAE/MFE is 1m resolution: entry and exit bars count in full, so heat can be overstated by up to a
  bar (the random baseline was measured the same way).
- The edge verdict needs 10+ winning trades before it says anything.
- The 1m setup scanner fires often (~100 signals by mid-morning); they are listed and drawn, but
  only 5m setups alert.
- Research findings in SPEC.md §9 drive the defaults; don't tune them away without new data.
