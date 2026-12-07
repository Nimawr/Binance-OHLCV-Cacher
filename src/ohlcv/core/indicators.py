"""Lightweight, zero-dependency technical indicators computed on cached OHLCV candles."""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence


def compute_ema(values: Sequence[float], period: int) -> Optional[float]:
    """Compute the latest Exponential Moving Average (EMA) for the given period."""
    if period <= 0 or len(values) < period:
        return None
    sma = sum(values[:period]) / period
    ema = sma
    k = 2.0 / (period + 1)
    for val in values[period:]:
        ema = (val * k) + (ema * (1.0 - k))
    return ema


def compute_rsi(closes: Sequence[float], period: int = 14) -> Optional[float]:
    """Compute the latest Wilder's Relative Strength Index (RSI)."""
    if period <= 0 or len(closes) <= period:
        return None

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

    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gain = delta if delta > 0 else 0.0
        loss = -delta if delta < 0 else 0.0
        avg_gain = ((avg_gain * (period - 1)) + gain) / period
        avg_loss = ((avg_loss * (period - 1)) + loss) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def compute_atr(candles: Sequence[Dict[str, Any]], period: int = 14) -> Optional[float]:
    """Compute the latest Wilder's Average True Range (ATR)."""
    if period <= 0 or len(candles) <= period:
        return None

    true_ranges = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i - 1]["close"])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        true_ranges.append(tr)

    if len(true_ranges) < period:
        return None

    atr = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        atr = ((atr * (period - 1)) + tr) / period
    return atr


def compute_indicators(candles: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute a summary dictionary of RSI(14), EMA(20), EMA(50), and ATR(14)."""
    if not candles:
        return {
            "rsi14": None,
            "ema20": None,
            "ema50": None,
            "atr14": None,
            "atr_pct": None,
        }

    closes = [float(c["close"]) for c in candles]
    latest_close = closes[-1]
    atr14 = compute_atr(candles, 14)
    atr_pct = (atr14 / latest_close * 100.0) if (atr14 is not None and latest_close > 0.0) else None

    return {
        "rsi14": compute_rsi(closes, 14),
        "ema20": compute_ema(closes, 20),
        "ema50": compute_ema(closes, 50),
        "atr14": atr14,
        "atr_pct": atr_pct,
    }
