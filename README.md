# NQ Live Dashboard

Read-only NQ/MNQ dashboard built on `pattern_engine/`. Full spec: [SPEC.md](SPEC.md). **No order code, ever.**

## Run (replay)

```bash
pip install -r requirements.txt
# data/nq_1m.parquet from github.com/hindsight-finance/Silver-Bullet-AM-Session
streamlit run app.py -- --replay data/nq_1m.parquet --date 2025-10-15 --speed 30
# or, same thing without the `--`:
python app.py --replay data/nq_1m.parquet --date 2025-10-15 --speed 30
```

`--start 09:25` starts the replay mid-day; earlier bars are backfilled instantly.
Streamlit's CLI rejects unknown flags, so `streamlit run` needs the `--` before script args.

## Run (live, ProjectX / TopstepX)

1. TopstepX → Settings → API: subscribe and generate a key.
2. `cp .env.example .env` and fill `PROJECT_X_USERNAME`, `PROJECT_X_API_KEY`.
3. Check the URLs under `projectx:` in `config.yaml` (other firms use other hosts) and `account_name`.
4. `streamlit run app.py -- --live`

Startup: login → front-month contract (e.g. NQZ5) → 5 trading days of 1m history → market hub
(trades/quotes) + user hub (account/positions/fills → live Day P&L). The dot is green while trades
flow, amber if connected but quiet > 30 s or the user hub is down, red if disconnected (auto-retry,
missed minutes are back-filled over REST). The feed has no order code; CI greps for it.

## Tests

```bash
python -m pytest -m "not slow"   # fast (~25 s)
python -m pytest                 # includes the full-day replay (~3 min)
```

## Status
- [x] Phase 1: replay core (ReplayFeed → BarBuilder → BarStore → Engine → State → chart + status card)
- [x] Phase 2: noise, extra levels, challenge, planner, news
- [x] Phase 3: ProjectX live feed (offline-tested; not yet run against the real API)
- [x] Phase 4: alerts (setup alerts 5m only) + journal, MAE/MFE edge panel, CSV export
- [ ] Phase 5: polish
