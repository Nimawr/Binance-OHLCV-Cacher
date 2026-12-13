"""Prepare base candle repairs and rebuild derived ratios in the cache worker."""

from __future__ import annotations

import concurrent.futures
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
from core.cache.storage import (
    _candle_write_lock,
    _interval_cache_candidates,
    _publish_staged_json,
    _stage_json_write,
)
from core.cache.sync import _prepare_ohlcv_sync
from core.config import _interval_to_ms
from network.rest import _compute_ratio_result

_LOG = logging.getLogger(__name__)
_REPAIR_MAX_WORKERS = 4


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


def _ratio_matches_expected(existing: Optional[Dict[str, Any]], expected: Dict[str, Any]) -> bool:
    if not existing or existing["candles"] != expected["candles"]:
        return False
    meta = existing["meta"]
    return (
        isinstance(meta, dict)
        and isinstance(meta.get("fetched_at_utc"), str)
        and all(
            meta.get(key) == value
            for key, value in expected["meta"].items()
            if key not in ("endpoint", "fetched_at_utc")
        )
    )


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
    if _ratio_matches_expected(existing, expected):
        return

    with _stage_json_write(ratio_path, expected) as staged:
        with ratio_write_lock, _candle_write_lock(ratio_path):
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
    healthy_series: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ordered_pairs = sorted(pairs, key=lambda pair: (_interval_to_ms(pair[1]), 0 if pair[0] == "BTCUSDT" else 1))
    for sym, iv in ordered_pairs:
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
                    healthy_series[(sym, iv)] = cached
                    continue
            pending.append((sym, iv))
        except Exception as exc:
            checked.append(CacheRepairResult((sym, iv), error=str(exc)))

    ratio_pending: List[Tuple[str, str]] = []
    if params["cache_ratio"]:
        for sym, iv in pairs:
            if cancelled.is_set() or stopped.is_set():
                return
            num = healthy_series.get((sym, iv))
            den = healthy_series.get(("BTCUSDT", iv))
            if sym == "BTCUSDT" or num is None or den is None:
                continue
            try:
                expected = _compute_ratio_result(num, den)
                if not expected["candles"]:
                    continue
                existing = read_cached_ratio_ohlcv(
                    sym, "BTCUSDT", iv, market=market, cache_dir=params["cache_dir"],
                )
                if not _ratio_matches_expected(existing, expected):
                    ratio_pending.append((sym, iv))
            except Exception:
                ratio_pending.append((sym, iv))
    healthy_series.clear()

    if cancelled.is_set() or stopped.is_set():
        return
    on_pending(
        pending
        + [(f"{sym}/BTCUSDT", iv) for sym, iv in ratio_pending]
        + [result.key for result in checked if result.error]
    )
    for result in checked:
        results.put(result)

    for sym, iv in ratio_pending:
        if cancelled.is_set() or stopped.is_set():
            return
        ratio_key = (f"{sym}/BTCUSDT", iv)
        try:
            _repair_cached_ratio(market, params["cache_dir"], sym, iv, cancelled, stopped, ratio_write_lock)
            results.put(CacheRepairResult(ratio_key))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            _LOG.warning("Could not rebuild %s/BTCUSDT %s ratio cache: %s", sym, iv, exc)
            results.put(CacheRepairResult(ratio_key, error=str(exc)))

    def _repair_one(sym: str, iv: str) -> Optional[CacheRepairResult]:
        if cancelled.is_set() or stopped.is_set():
            return None
        try:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=params["cache_dir"])
            repaired, _ = _prepare_ohlcv_sync(
                cached, sym, iv, market, cache_limit, timeout=params["timeout"], proxy=params["proxy"],
            )
            return CacheRepairResult((sym, iv), baseline=cached, repaired=repaired)
        except Exception as exc:
            return CacheRepairResult((sym, iv), error=str(exc))

    if len(pending) <= 1:
        for sym, iv in pending:
            result = _repair_one(sym, iv)
            if result is None or cancelled.is_set() or stopped.is_set():
                return
            results.put(result)
        return

    workers = min(_REPAIR_MAX_WORKERS, len(pending))
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ohlcv-repair")
    try:
        futures = [pool.submit(_repair_one, sym, iv) for sym, iv in pending]
        for fut in concurrent.futures.as_completed(futures):
            if cancelled.is_set() or stopped.is_set():
                return
            result = fut.result()
            if result is not None:
                results.put(result)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
