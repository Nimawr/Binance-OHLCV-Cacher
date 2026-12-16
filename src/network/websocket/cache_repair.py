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
    detect_candle_gaps,
    detect_price_anomalies,
    read_cached_ohlcv,
)
from core.cache.gaps import _heal_anomalous_candles
from core.cache.backfill import is_backfill_active
from core.cache.storage import (
    _atomic_write_json,
    _candle_write_lock,
    _manifest_file_path,
    _read_manifest_file,
)
from core.cache.sync import _prepare_ohlcv_sync
from core.config import _interval_to_ms
from network.rest import get_server_now_ms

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


def repair_cached_series(
    params: Dict[str, Any],
    pairs: List[Tuple[str, str]],
    cancelled: Event,
    stopped: Event,
    results: SimpleQueue[CacheRepairResult],
    on_pending: Callable[[List[Tuple[str, str]]], None],
    ratio_write_lock: Lock,
    get_mem_candles: Optional[Callable[[str, str, str, Optional[int]], Optional[Dict[str, Any]]]] = None,
) -> None:
    market = params["market"]
    cache_limit = params["cache_limit"]
    min_len = cache_limit if cache_limit > 0 else 50

    pending: List[Tuple[str, str]] = []
    checked: List[CacheRepairResult] = []
    healthy_series: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ordered_pairs = sorted(pairs, key=lambda pair: (_interval_to_ms(pair[1]), 0 if pair[0] == "BTCUSDT" else 1))
    for sym, iv in ordered_pairs:
        if cancelled.is_set() or stopped.is_set():
            return
        if is_backfill_active(market, sym, iv):
            continue
        try:
            in_ram = (
                get_mem_candles(market, sym, iv, cache_limit if cache_limit > 0 else None)
                if get_mem_candles is not None
                else None
            )
            from_ram = in_ram is not None and bool(in_ram.get("candles"))
            cached = in_ram if from_ram else read_cached_ohlcv(
                sym, iv, market=market, cache_dir=params["cache_dir"],
                limit=cache_limit if cache_limit > 0 else None,
            )
            candles = cached["candles"] if cached else []
            manifest_path = _manifest_file_path(params["cache_dir"], market, sym, iv)
            manifest = _read_manifest_file(manifest_path) if not from_ram else None
            verified_ts = int(manifest.get("verified_until_ts") or 0) if manifest else 0
            scan_start_idx = 0
            if verified_ts > 0 and candles:
                for idx, c in enumerate(candles):
                    if int(c["timestamp"]) >= verified_ts:
                        scan_start_idx = max(0, idx - 1)
                        break
            window = candles[scan_start_idx:]
            bad_ts = detect_price_anomalies(window, iv) if candles else []
            has_unclosed_past = any(not c.get("is_closed") for c in candles[:-1])
            if len(candles) >= min_len and not detect_candle_gaps(candles, iv) and not bad_ts and not has_unclosed_past:
                now_ms = get_server_now_ms()
                interval_ms = _interval_to_ms(iv)
                last_open_ms = int(candles[-1]["timestamp"])
                if now_ms - last_open_ms < interval_ms:
                    if not from_ram:
                        closed_ts = [int(c["timestamp"]) for c in candles if c.get("is_closed")]
                        if closed_ts and manifest_path.is_file() and closed_ts[-1] > verified_ts:
                            with _candle_write_lock(manifest_path):
                                m = _read_manifest_file(manifest_path)
                                if m is not None and int(m.get("verified_until_ts") or 0) < closed_ts[-1]:
                                    m["verified_until_ts"] = closed_ts[-1]
                                    _atomic_write_json(manifest_path, m)
                    checked.append(
                        CacheRepairResult((sym, iv))
                        if from_ram
                        else CacheRepairResult((sym, iv), baseline=cached, repaired=cached)
                    )
                    healthy_series[(sym, iv)] = cached
                    continue
            pending.append((sym, iv))
        except Exception as exc:
            checked.append(CacheRepairResult((sym, iv), error=str(exc)))

    if cancelled.is_set() or stopped.is_set():
        return
    on_pending(pending + [result.key for result in checked if result.error])
    for result in checked:
        results.put(result)

    def _repair_one(sym: str, iv: str) -> Optional[CacheRepairResult]:
        if cancelled.is_set() or stopped.is_set():
            return None
        try:
            cached = read_cached_ohlcv(
                sym, iv, market=market, cache_dir=params["cache_dir"],
                limit=cache_limit if cache_limit > 0 else None,
            )
            repaired, _ = _prepare_ohlcv_sync(
                cached, sym, iv, market, cache_limit, timeout=params["timeout"], proxy=params["proxy"],
            )
            r_candles = repaired.get("candles") or []
            manifest_path = _manifest_file_path(params["cache_dir"], market, sym, iv)
            manifest = _read_manifest_file(manifest_path)
            verified_ts = int(manifest.get("verified_until_ts") or 0) if manifest else 0
            scan_start_idx = 0
            if verified_ts > 0 and r_candles:
                for idx, c in enumerate(r_candles):
                    if int(c["timestamp"]) >= verified_ts:
                        scan_start_idx = max(0, idx - 1)
                        break
            bad_ts = detect_price_anomalies(r_candles[scan_start_idx:], iv) if r_candles else []
            if bad_ts:
                merged_by_ts = {int(c["timestamp"]): c for c in r_candles}
                if _heal_anomalous_candles(
                    merged_by_ts, bad_ts, sym, iv, market, timeout=params["timeout"], proxy=params["proxy"],
                ) > 0:
                    repaired = {
                        "meta": repaired["meta"],
                        "candles": [merged_by_ts[ts] for ts in sorted(merged_by_ts)],
                    }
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
