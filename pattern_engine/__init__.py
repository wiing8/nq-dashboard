"""pattern_engine: candle/chart pattern detection, regime filter and setup
scanner for the NQ Funded Playbook (setups A-D).

Quick use:
    from pattern_engine import analyze, scan, report
    frame = analyze(bars)          # bars: OHLCV DataFrame, 1-5m, ET
    signals = scan(frame)
    print(report(frame, signals))
"""
from .signals import ScanConfig, analyze, scan
from .status import report
from .candles import PATTERNS
from . import backtest

__all__ = ["ScanConfig", "analyze", "scan", "report", "PATTERNS", "backtest"]
__version__ = "0.1.0"
