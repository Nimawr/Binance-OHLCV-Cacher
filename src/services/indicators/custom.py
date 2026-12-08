"""Custom indicator specification parsing, summary, and series aggregation."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from .atr import compute_atr, compute_atr_series
from .ema import compute_ema, compute_ema_series
from .macd import compute_macd, compute_macd_series
from .rsi import compute_rsi, compute_rsi_series
from .sma import compute_sma, compute_sma_series

_DEFAULT_CUSTOM_SPEC: Dict[str, Any] = {
    "ema": [20, 50, 200],
    "sma": [20, 50, 200],
    "rsi": [14],
    "atr": [14],
    "atr_pct": True,
    "macd": [{"fast": 12, "slow": 26, "signal": 9}],
}

_PERIOD_NAME_RE = re.compile(r"^(ema|sma|rsi|atr)(\d+)$")


def compute_indicators(candles: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute a summary dictionary of RSI(14), EMA(20/50/200), SMA(20/50/200), MACD(12,26,9), and ATR(14)."""
    if not candles:
        return {
            "rsi14": None,
            "ema20": None,
            "ema50": None,
            "ema200": None,
            "sma20": None,
            "sma50": None,
            "sma200": None,
            "macd": None,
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
        "ema200": compute_ema(closes, 200),
        "sma20": compute_sma(closes, 20),
        "sma50": compute_sma(closes, 50),
        "sma200": compute_sma(closes, 200),
        "macd": compute_macd(closes, 12, 26, 9),
        "atr14": atr14,
        "atr_pct": atr_pct,
    }


def _normalize_period_list(raw: Any, name: str) -> List[int]:
    items = [raw] if isinstance(raw, int) and not isinstance(raw, bool) else raw
    if not isinstance(items, list):
        raise ValueError(f"'{name}' must be an integer or list of positive integers.")
    out: List[int] = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0 or item > 1000:
            raise ValueError(f"Each '{name}' period must be an integer between 1 and 1000.")
        if item not in out:
            out.append(item)
    return out


def _normalize_macd_entry(raw: Any) -> Dict[str, int]:
    if raw is True:
        return {"fast": 12, "slow": 26, "signal": 9}
    if not isinstance(raw, dict):
        raise ValueError("Each 'macd' config must be an object like {'fast': 12, 'slow': 26, 'signal': 9}.")
    fast = int(raw.get("fast", 12))
    slow = int(raw.get("slow", 26))
    signal = int(raw.get("signal", 9))
    if fast <= 0 or slow <= 0 or signal <= 0 or fast >= slow:
        raise ValueError("MACD requires positive integers with fast < slow.")
    return {"fast": fast, "slow": slow, "signal": signal}


def parse_indicator_spec(spec: Any = None) -> Dict[str, Any]:
    """Normalize an indicator specification (None, list of names, or dict of custom configs)."""
    if spec is None:
        return {
            "ema": list(_DEFAULT_CUSTOM_SPEC["ema"]),
            "sma": list(_DEFAULT_CUSTOM_SPEC["sma"]),
            "rsi": list(_DEFAULT_CUSTOM_SPEC["rsi"]),
            "atr": list(_DEFAULT_CUSTOM_SPEC["atr"]),
            "atr_pct": True,
            "macd": [dict(m) for m in _DEFAULT_CUSTOM_SPEC["macd"]],
        }

    if isinstance(spec, list):
        if not spec:
            raise ValueError("'indicators' list cannot be empty.")
        parsed: Dict[str, Any] = {"ema": [], "sma": [], "rsi": [], "atr": [], "atr_pct": False, "macd": []}
        for raw_item in spec:
            token = str(raw_item).strip().lower()
            if token == "macd":
                cfg = {"fast": 12, "slow": 26, "signal": 9}
                if cfg not in parsed["macd"]:
                    parsed["macd"].append(cfg)
            elif token == "atr_pct":
                parsed["atr_pct"] = True
            else:
                m = _PERIOD_NAME_RE.match(token)
                if not m:
                    raise ValueError(
                        f"Unsupported indicator '{raw_item}'. Use names like ema9, sma50, rsi14, atr14, atr_pct, macd."
                    )
                kind, period_str = m.group(1), m.group(2)
                period = int(period_str)
                if period <= 0 or period > 1000:
                    raise ValueError(f"Indicator period out of range in '{raw_item}'.")
                if period not in parsed[kind]:
                    parsed[kind].append(period)
        return parsed

    if isinstance(spec, dict):
        if not spec:
            raise ValueError("'indicators' object cannot be empty.")
        parsed = {"ema": [], "sma": [], "rsi": [], "atr": [], "atr_pct": False, "macd": []}
        for key, val in spec.items():
            k = str(key).strip().lower()
            if k in ("ema", "sma", "rsi", "atr"):
                parsed[k] = _normalize_period_list(val, k)
            elif k == "atr_pct":
                parsed["atr_pct"] = bool(val)
            elif k == "macd":
                if val is False or val is None:
                    parsed["macd"] = []
                elif isinstance(val, list):
                    parsed["macd"] = [_normalize_macd_entry(item) for item in val]
                else:
                    parsed["macd"] = [_normalize_macd_entry(val)]
            else:
                raise ValueError(f"Unsupported indicator key '{key}'. Allowed: ema, sma, rsi, atr, atr_pct, macd.")
        return parsed

    raise ValueError("'indicators' must be a list of indicator names or a configuration object.")


def _tail(series: Sequence[Any], history: int) -> List[Any]:
    return list(series[-history:]) if history > 0 else []


def compute_custom_indicators(
    candles: Sequence[Dict[str, Any]],
    spec: Any = None,
    history: int = 1,
) -> Dict[str, Any]:
    """Compute custom EMA, SMA, RSI, ATR, and MACD indicators with optional tail history."""
    hist = max(1, int(history))
    cfg = parse_indicator_spec(spec)
    closes = [float(c["close"]) for c in candles] if candles else []
    out: Dict[str, Any] = {}

    if hist > 1:
        out["timestamps"] = _tail([c.get("timestamp", c.get("open_time")) for c in candles], hist)

    for period in cfg["ema"]:
        series = compute_ema_series(closes, period)
        out[f"ema{period}"] = _tail(series, hist) if hist > 1 else (series[-1] if series else None)

    for period in cfg["sma"]:
        series = compute_sma_series(closes, period)
        out[f"sma{period}"] = _tail(series, hist) if hist > 1 else (series[-1] if series else None)

    for period in cfg["rsi"]:
        series = compute_rsi_series(closes, period)
        out[f"rsi{period}"] = _tail(series, hist) if hist > 1 else (series[-1] if series else None)

    atr14_series: Optional[List[Optional[float]]] = None
    for period in cfg["atr"]:
        series = compute_atr_series(candles, period)
        if period == 14:
            atr14_series = series
        out[f"atr{period}"] = _tail(series, hist) if hist > 1 else (series[-1] if series else None)

    if cfg["atr_pct"]:
        if atr14_series is None:
            atr14_series = compute_atr_series(candles, 14)
        pct_series: List[Optional[float]] = [
            (a / cl * 100.0) if (a is not None and cl > 0.0) else None
            for a, cl in zip(atr14_series, closes)
        ]
        out["atr_pct"] = _tail(pct_series, hist) if hist > 1 else (pct_series[-1] if pct_series else None)

    macd_cfgs: List[Dict[str, int]] = cfg["macd"]
    multi_macd = len(macd_cfgs) > 1
    for mcfg in macd_cfgs:
        key = f"macd_{mcfg['fast']}_{mcfg['slow']}_{mcfg['signal']}" if multi_macd else "macd"
        if hist > 1:
            m_series = compute_macd_series(closes, fast=mcfg["fast"], slow=mcfg["slow"], signal=mcfg["signal"])
            out[key] = {
                "macd": _tail(m_series["macd"], hist),
                "signal": _tail(m_series["signal"], hist),
                "histogram": _tail(m_series["histogram"], hist),
            }
        else:
            out[key] = compute_macd(closes, fast=mcfg["fast"], slow=mcfg["slow"], signal=mcfg["signal"])

    return out
