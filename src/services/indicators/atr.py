"""Wilder's Average True Range (ATR) indicator calculations."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence


def compute_atr_series(candles: Sequence[Dict[str, Any]], period: int = 14) -> List[Optional[float]]:
    """Compute the full Wilder's Average True Range (ATR) series aligned with candles."""
    n = len(candles)
    if period <= 0 or n <= period:
        return [None] * n

    true_ranges: List[float] = []
    for i in range(1, n):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i - 1]["close"])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        true_ranges.append(tr)

    if len(true_ranges) < period:
        return [None] * n

    series: List[Optional[float]] = [None] * period
    atr = sum(true_ranges[:period]) / period
    series.append(atr)
    for tr in true_ranges[period:]:
        atr = ((atr * (period - 1)) + tr) / period
        series.append(atr)
    return series


def compute_atr(candles: Sequence[Dict[str, Any]], period: int = 14) -> Optional[float]:
    """Compute the latest Wilder's Average True Range (ATR)."""
    if period <= 0 or len(candles) <= period:
        return None
    return compute_atr_series(candles, period)[-1]
