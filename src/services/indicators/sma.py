"""Simple Moving Average (SMA) indicator calculations."""

from __future__ import annotations

from typing import List, Optional, Sequence


def compute_sma_series(values: Sequence[float], period: int) -> List[Optional[float]]:
    """Compute the full Simple Moving Average (SMA) series aligned with values."""
    if period <= 0 or len(values) < period:
        return [None] * len(values)
    series: List[Optional[float]] = [None] * (period - 1)
    window_sum = sum(values[:period])
    series.append(window_sum / period)
    for idx in range(period, len(values)):
        window_sum += values[idx] - values[idx - period]
        series.append(window_sum / period)
    return series


def compute_sma(values: Sequence[float], period: int) -> Optional[float]:
    """Compute the latest Simple Moving Average (SMA) for the given period."""
    if period <= 0 or len(values) < period:
        return None
    return sum(values[-period:]) / period
