"""Moving Average Convergence Divergence (MACD) indicator calculations."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .ema import compute_ema_series


def compute_macd_series(
    closes: Sequence[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> Dict[str, List[Optional[float]]]:
    """Compute aligned MACD line, signal line, and histogram series."""
    n = len(closes)
    empty: Dict[str, List[Optional[float]]] = {
        "macd": [None] * n,
        "signal": [None] * n,
        "histogram": [None] * n,
    }
    if fast <= 0 or slow <= 0 or signal <= 0 or fast >= slow or n < slow:
        return empty

    fast_series = compute_ema_series(closes, fast)
    slow_series = compute_ema_series(closes, slow)
    macd_line: List[Optional[float]] = [
        (f - s) if (f is not None and s is not None) else None
        for f, s in zip(fast_series, slow_series)
    ]
    valid_macd = [v for v in macd_line[slow - 1 :] if v is not None]
    sig_valid = compute_ema_series(valid_macd, signal)
    signal_line: List[Optional[float]] = ([None] * (slow - 1)) + sig_valid
    histogram: List[Optional[float]] = [
        (m - s) if (m is not None and s is not None) else None
        for m, s in zip(macd_line, signal_line)
    ]
    return {
        "macd": macd_line,
        "signal": signal_line,
        "histogram": histogram,
    }


def compute_macd(
    closes: Sequence[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> Optional[Dict[str, float]]:
    """Compute the latest MACD line, signal line, and histogram."""
    if fast <= 0 or slow <= 0 or signal <= 0 or fast >= slow:
        return None
    if len(closes) < slow + signal - 1:
        return None

    series = compute_macd_series(closes, fast=fast, slow=slow, signal=signal)
    macd_val = series["macd"][-1]
    signal_val = series["signal"][-1]
    hist_val = series["histogram"][-1]
    if macd_val is None or signal_val is None or hist_val is None:
        return None
    return {
        "macd": macd_val,
        "signal": signal_val,
        "histogram": hist_val,
    }
