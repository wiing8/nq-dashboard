# pattern_engine

Candle pattern detection, regime filter and setup scanner for the **NQ Funded Playbook** (setups A–D). It's built to drop into the Streamlit/Plotly NQ ICT dashboard as one more module.

## Install

```bash
pip install pandas numpy plotly        # streamlit only needed for the panel
cp -r pattern_engine/ <your-dashboard-repo>/
```

## Use

```python
from pattern_engine import analyze, scan, report, backtest

frame   = analyze(bars, news_events=["2026-12-05 08:30"])  # 1–5m OHLCV, ET or tz-aware
signals = scan(frame)                                       # setups A–D, entry/stop/target/R
card    = report(frame, signals)                            # screenshot-protocol status card
```

`bars` = a DataFrame with open/high/low/close(/volume) columns (any case) and a DatetimeIndex. A naive index is treated as ET.

**In the Streamlit app**

```python
from pattern_engine.streamlit_panel import render_panel
render_panel(bars_from_projectx_feed, news_events=todays_releases)
```

The panel shows the regime, the allowed setups and the status card, then a chart with regime shading, Keltner bands, trigger patterns and signals. Two expanders hold a backtest on the loaded bars and candle hit rates compared with the book numbers.

**Overlay on your existing figure**

```python
from pattern_engine import plotting
plotting.add_regime_bands(fig, frame)
plotting.add_patterns(fig, frame)      # trigger-role patterns only, by default
plotting.add_signals(fig, signals)
```

## What's in it

| Module | Contents |
| --- | --- |
| `indicators.py` | ATR, ADX/DI, Keltner (20 EMA ± 2 ATR), MACD + histogram streak (STTS 3-bar rule), EMA 8/21, RSI, stochastic, momentum, and the 1997 thesis composite (experimental) |
| `candles.py` | 32 patterns. `PATTERNS` holds each one's direction, playbook role (trigger/context/ignore) and GFF hit rate. Also `activated()` (next-bar break) and `triggers()` |
| `levels.py` | PDH/PDL, Asia (20–24 ET) and London (02–05 ET) ranges, fractal swings, sweeps (wick beyond, close back inside), unfilled 3-bar FVGs |
| `regime.py` | TREND_UP / TREND_DOWN / RANGE / CHOP / TRANSITION / NEWS_LOCK, plus which setups each regime allows |
| `signals.py` | `analyze()` runs everything; `scan()` finds setups A–D. `ScanConfig` holds the knobs (min R, stop buffer, lunch filter, RTH only) |
| `backtest.py` | `simulate()` (bracket orders; stop and target in the same bar counts as a loss), `summarize()`, `pattern_stats()` (NQ hit rate vs the book's) |
| `status.py` | `report()` returns the status card: regime, bias, nearest levels, setup status, what to wait for |

## Rules baked in

- **No lookahead.** Every value at bar *t* uses bars ≤ *t*. Session levels appear only after the session closes; swings appear only once confirmed (k=2). A test truncates the data and checks that nothing earlier changes.
- **Minimum 2R** to the first target, or there's no signal. Targets are the nearest liquidity level (swing, PDH/PDL, session high/low, Keltner band) that still pays 2R.
- **Stops are at least 0.5×ATR.** A tighter structural stop gets widened, and the 2R check runs again.
- **Lunch (11:30–13:30 ET) is skipped** by default. `rth_only=True` restricts signals to 09:30–15:30.
- Setup D is a **limit order on the retest** of the broken box edge. It expires after 3 bars if not filled.

## Hit rates

`book_hit_rate` is the GFF number in the pattern's own direction. For patterns that historically did the opposite (hanging man, bearish harami), it's 1 − the continuation rate, so it falls below 50%. Those numbers come from daily stock data. Run `backtest.pattern_stats(analyze(your_nq_history))` to see how each pattern does on your bars and timeframe. Patterns are graded "decided" when price reaches ±1 ATR within 12 bars.

## Tests

```bash
python -m pytest -q     # 25 tests: detectors, levels, regime, no-lookahead, scanner, backtest
```

The tests use synthetic random-walk bars, so the backtest numbers in them mean nothing. Results only count once it's run on real NQ history.
