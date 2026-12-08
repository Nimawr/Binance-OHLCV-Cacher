"""Exponential Moving Average (EMA) indicator calculations."""

from __future__ import annotations

from typing import List, Optional, Sequence


def compute_ema_series(values: Sequence[float], period: int) -> List[Optional[float]]:
    """Compute the full Exponential Moving Average (EMA) series aligned with values."""
    if period <= 0 or len(values) < period:
        return [None] * len(values)
    series: List[Optional[float]] = [None] * (period - 1)
    ema = sum(values[:period]) / period
    series.append(ema)
    k = 2.0 / (period + 1)
    for val in values[period:]:
        ema = (val * k) + (ema * (1.0 - k))
        series.append(ema)
    return series


def compute_ema(values: Sequence[float], period: int) -> Optional[float]:
    """Compute the latest Exponential Moving Average (EMA) for the given period."""
    if period <= 0 or len(values) < period:
        return None
    return compute_ema_series(values, period)[-1]
