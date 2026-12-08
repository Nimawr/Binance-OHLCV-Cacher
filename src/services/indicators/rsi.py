"""Wilder's Relative Strength Index (RSI) indicator calculations."""

from __future__ import annotations

from typing import List, Optional, Sequence


def compute_rsi_series(closes: Sequence[float], period: int = 14) -> List[Optional[float]]:
    """Compute the full Wilder's Relative Strength Index (RSI) series aligned with closes."""
    n = len(closes)
    if period <= 0 or n <= period:
        return [None] * n

    series: List[Optional[float]] = [None] * period
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        if delta >= 0:
            gains += delta
        else:
            losses -= delta

    avg_gain = gains / period
    avg_loss = losses / period

    def _rsi_val(ag: float, al: float) -> float:
        if al == 0.0:
            return 100.0 if ag > 0.0 else 50.0
        rs = ag / al
        return 100.0 - (100.0 / (1.0 + rs))

    series.append(_rsi_val(avg_gain, avg_loss))
    for i in range(period + 1, n):
        delta = closes[i] - closes[i - 1]
        gain = delta if delta > 0 else 0.0
        loss = -delta if delta < 0 else 0.0
        avg_gain = ((avg_gain * (period - 1)) + gain) / period
        avg_loss = ((avg_loss * (period - 1)) + loss) / period
        series.append(_rsi_val(avg_gain, avg_loss))
    return series


def compute_rsi(closes: Sequence[float], period: int = 14) -> Optional[float]:
    """Compute the latest Wilder's Relative Strength Index (RSI)."""
    if period <= 0 or len(closes) <= period:
        return None
    return compute_rsi_series(closes, period)[-1]
