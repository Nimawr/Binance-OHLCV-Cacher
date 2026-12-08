"""Low-level JSON cache file paths, atomic writes, reads, and result slicing."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol


def _cache_file_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return Path(cache_dir) / market.strip().lower() / normalize_symbol(symbol) / f"{normalize_interval(interval)}.json"


def _ratio_cache_file_path(
    cache_dir: str,
    market: str,
    numerator: str,
    denominator: str,
    interval: str,
) -> Path:
    return (
        Path(cache_dir)
        / market.strip().lower()
        / normalize_symbol(numerator)
        / f"vs_{normalize_symbol(denominator)}"
        / f"{normalize_interval(interval)}.json"
    )


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path = path.parent / tmp_name
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    os.replace(tmp_path, path)


def _slice_result(result: Dict[str, Any], limit: int) -> Dict[str, Any]:
    candles = result["candles"]
    if limit <= 0 or len(candles) <= limit:
        return result
    sliced = candles[-limit:]
    meta = dict(result["meta"])
    meta["count"] = len(sliced)
    if sliced:
        first_open = sliced[0]["open"]
        last_close = sliced[-1]["close"]
        pct_change = ((last_close - first_open) / first_open * 100.0) if first_open else 0.0
        meta.update(
            {
                "start_utc": sliced[0]["datetime_utc"],
                "end_utc": sliced[-1]["datetime_utc"],
                "latest_close": last_close,
                "latest_candle_closed": sliced[-1]["is_closed"],
                "period_high": max(c["high"] for c in sliced),
                "period_low": min(c["low"] for c in sliced),
                "period_change_pct": round(pct_change, 4),
            }
        )
    return {"meta": meta, "candles": sliced}


def _read_cache_json_file(path: Path, limit: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or "candles" not in data or "meta" not in data:
            return None
        if limit is not None and limit > 0:
            return _slice_result(data, limit)
        return data
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return None


def read_cached_ohlcv(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    limit: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Read cached OHLCV JSON for (market, symbol, interval) if present and valid."""
    return _read_cache_json_file(_cache_file_path(cache_dir, market, symbol, interval), limit=limit)


def read_cached_ratio_ohlcv(
    numerator: str,
    denominator: str = "BTCUSDT",
    interval: str = "1h",
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    limit: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Read cached synthetic ratio JSON for (market, numerator/denominator, interval) if present."""
    path = _ratio_cache_file_path(cache_dir, market, numerator, denominator, interval)
    return _read_cache_json_file(path, limit=limit)
