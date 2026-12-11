"""Prepare base candle repairs and rebuild derived ratios in the cache worker."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Lock
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.cache import (
    _cache_file_path,
    _ratio_cache_file_path,
    detect_candle_gaps,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
)
from core.cache.storage import _interval_cache_candidates, _publish_staged_json, _stage_json_write
from core.cache.sync import _prepare_ohlcv_sync
from core.config import _interval_to_ms
from network.rest import _compute_ratio_result

_LOG = logging.getLogger(__name__)


@dataclass
class CacheRepairResult:
    key: Tuple[str, str]
    baseline: Optional[Dict[str, Any]] = None
    repaired: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


def _file_stamp(path: Path) -> Optional[Tuple[int, int, int]]:
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return None


def _repair_cached_ratio(
    market: str,
    cache_dir: str,
    symbol: str,
    interval: str,
    cancelled: Event,
    stopped: Event,
    ratio_write_lock: Lock,
) -> None:
    ratio_path = _ratio_cache_file_path(cache_dir, market, symbol, "BTCUSDT", interval)
    inputs = tuple(
        candidate
        for path in (
            _cache_file_path(cache_dir, market, symbol, interval),
            _cache_file_path(cache_dir, market, "BTCUSDT", interval),
            ratio_path,
        )
        for candidate in _interval_cache_candidates(path, interval)
    )
    expected_stamps = tuple(map(_file_stamp, inputs))
    numerator = read_cached_ohlcv(symbol, interval, market=market, cache_dir=cache_dir)
    denominator = read_cached_ohlcv("BTCUSDT", interval, market=market, cache_dir=cache_dir)
    if not numerator or not denominator:
        return
    for series in (numerator, denominator):
        if not series["candles"] or detect_candle_gaps(series["candles"], interval):
            return

    expected = _compute_ratio_result(numerator, denominator)
    if not expected["candles"]:
        return
    existing = read_cached_ratio_ohlcv(symbol, "BTCUSDT", interval, market=market, cache_dir=cache_dir)
    if existing and existing["candles"] == expected["candles"]:
        meta = existing["meta"]
        if isinstance(meta, dict) and isinstance(meta.get("fetched_at_utc"), str) and all(
            meta.get(key) == value for key, value in expected["meta"].items()
            if key not in ("endpoint", "fetched_at_utc")
        ):
            return

    with _stage_json_write(ratio_path, expected) as staged:
        with ratio_write_lock:
            # The live writer may have published newer data while we serialized.
            if cancelled.is_set() or stopped.is_set() or tuple(map(_file_stamp, inputs)) != expected_stamps:
                return
            _publish_staged_json(staged, ratio_path)


def repair_cached_series(
    params: Dict[str, Any],
    pairs: List[Tuple[str, str]],
    cancelled: Event,
    stopped: Event,
    results: SimpleQueue[CacheRepairResult],
    on_pending: Callable[[List[Tuple[str, str]]], None],
    ratio_write_lock: Lock,
) -> None:
    market = params["market"]
    cache_limit = params["cache_limit"]
    min_len = min(cache_limit, 50) if cache_limit > 0 else 50

    pending: List[Tuple[str, str]] = []
    checked: List[CacheRepairResult] = []
    for sym, iv in sorted(pairs, key=lambda pair: _interval_to_ms(pair[1])):
        if cancelled.is_set() or stopped.is_set():
            return
        try:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=params["cache_dir"])
            candles = cached["candles"] if cached else []
            if len(candles) >= min_len and not detect_candle_gaps(candles, iv):
                now_ms = int(time.time() * 1000)
                interval_ms = _interval_to_ms(iv)
                last_open_ms = int(candles[-1]["timestamp"])
                fetched_ms = int(cached["meta"].get("fetched_at_ms") or 0)
                if now_ms - last_open_ms < interval_ms or now_ms - fetched_ms < interval_ms:
                    checked.append(CacheRepairResult((sym, iv)))
                    continue
            pending.append((sym, iv))
        except Exception as exc:
            checked.append(CacheRepairResult((sym, iv), error=str(exc)))

    if cancelled.is_set() or stopped.is_set():
        return
    on_pending(pending + [result.key for result in checked if result.error])
    for result in checked:
        results.put(result)

    if params["cache_ratio"]:
        healthy = {result.key for result in checked if not result.error}
        for sym, iv in pairs:
            if cancelled.is_set() or stopped.is_set():
                return
            if sym == "BTCUSDT" or (sym, iv) not in healthy or ("BTCUSDT", iv) not in healthy:
                continue
            try:
                _repair_cached_ratio(market, params["cache_dir"], sym, iv, cancelled, stopped, ratio_write_lock)
            except (OSError, KeyError, TypeError, ValueError) as exc:
                _LOG.warning("Could not rebuild %s/BTCUSDT %s ratio cache: %s", sym, iv, exc)

    for sym, iv in pending:
        if cancelled.is_set() or stopped.is_set():
            return
        try:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=params["cache_dir"])
            repaired, _ = _prepare_ohlcv_sync(
                cached, sym, iv, market, cache_limit, timeout=params["timeout"], proxy=params["proxy"],
            )
            result = CacheRepairResult((sym, iv), baseline=cached, repaired=repaired)
        except Exception as exc:
            result = CacheRepairResult((sym, iv), error=str(exc))

        if cancelled.is_set() or stopped.is_set():
            return
        results.put(result)
        if cancelled.wait(0.12):
            return
