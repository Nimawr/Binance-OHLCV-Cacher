"""Candle gap detection and REST backfill helpers."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.config import (
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_LIMIT,
    DEFAULT_SYNC_INTERVALS,
    _interval_to_ms,
    normalize_interval,
)
from network import rest as _rest
from .storage import read_cached_ohlcv


def detect_candle_gaps(
    candles: Sequence[Dict[str, Any]],
    interval: str,
) -> List[Tuple[int, int, int]]:
    """
    Detect missing candle intervals in a sorted list of candles.
    Returns a list of (gap_start_ms, gap_end_ms, missing_count).
    Skips strict gap checks for variable-length '1M' monthly candles unless > 35 days.
    """
    if len(candles) < 2:
        return []
    norm_iv = normalize_interval(interval)
    step_ms = _interval_to_ms(norm_iv)
    tolerance_ms = int(step_ms * 1.2) if norm_iv == "1M" else step_ms

    gaps: List[Tuple[int, int, int]] = []
    for idx in range(1, len(candles)):
        prev_ts = int(candles[idx - 1]["timestamp"])
        curr_ts = int(candles[idx]["timestamp"])
        diff = curr_ts - prev_ts
        if diff > tolerance_ms:
            missing = max(1, (diff // step_ms) - 1)
            gap_start = prev_ts + step_ms
            gap_end = curr_ts - step_ms
            if gap_start <= gap_end:
                gaps.append((gap_start, gap_end, missing))
    return gaps


def _backfill_gaps_for_candles(
    merged_by_ts: Dict[int, Dict[str, Any]],
    symbol: str,
    interval: str,
    market: str,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> int:
    """Fetch missing candles for any detected gaps and merge them into merged_by_ts."""
    if len(merged_by_ts) < 2:
        return 0
    ordered = [merged_by_ts[ts] for ts in sorted(merged_by_ts.keys())]
    gaps = detect_candle_gaps(ordered, interval)
    if not gaps:
        return 0

    step_ms = _interval_to_ms(interval)
    healed = 0
    for gap_start, gap_end, missing_count in gaps:
        req_limit = max(missing_count + 2, 10)
        try:
            gap_res = _rest.fetch_ohlcv(
                symbol=symbol,
                interval=interval,
                limit=req_limit,
                market=market,
                start_time=str(gap_start),
                end_time=str(gap_end + step_ms),
                timeout=timeout,
                proxy=proxy,
            )
            for c in gap_res.get("candles", []):
                ts = int(c["timestamp"])
                if ts not in merged_by_ts:
                    healed += 1
                merged_by_ts[ts] = c
        except Exception:
            continue
    return healed


def repair_watchlist_gaps(
    symbols: Sequence[str],
    intervals: Sequence[str] = DEFAULT_SYNC_INTERVALS,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    cache_limit: int = DEFAULT_CACHE_LIMIT,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Scan cached files for gaps and backfill them via REST."""
    from .sync import sync_ohlcv_to_cache

    scanned = 0
    gaps_found = 0
    healed_candles = 0
    repaired_files = 0

    for sym in symbols:
        for iv in intervals:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=cache_dir)
            if not cached or not cached.get("candles"):
                continue
            scanned += 1
            gaps = detect_candle_gaps(cached["candles"], iv)
            if not gaps:
                continue
            gaps_found += len(gaps)
            _, status = sync_ohlcv_to_cache(
                symbol=sym,
                interval=iv,
                market=market,
                cache_dir=cache_dir,
                cache_limit=cache_limit,
                timeout=timeout,
                proxy=proxy,
            )
            repaired_files += 1
            if "healed +" in status:
                try:
                    part = status.split("healed +", 1)[1].rstrip(")")
                    healed_candles += int(part)
                except ValueError:
                    pass

    return {
        "scanned_files": scanned,
        "gaps_found": gaps_found,
        "repaired_files": repaired_files,
        "healed_candles": healed_candles,
    }
