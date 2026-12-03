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

## Tests

```bash
python -m pytest -m "not slow"   # fast (~25 s)
python -m pytest                 # includes the full-day replay (~3 min)
```

## Status
- [x] Phase 1: replay core (ReplayFeed → BarBuilder → BarStore → Engine → State → chart + status card)
- [ ] Phase 2: noise, extra levels, challenge, planner, news
- [ ] Phase 3: ProjectX live feed
- [ ] Phase 4: alerts + journal
- [ ] Phase 5: polish
