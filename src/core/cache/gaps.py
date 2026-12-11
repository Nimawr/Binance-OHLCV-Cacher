"""Candle gap detection and REST backfill helpers."""

from __future__ import annotations

from datetime import datetime, timezone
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


def _month_offset(ts: int, offset: int) -> int:
    month = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
    year, month_index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return int(month.replace(year=year, month=month_index + 1, day=1).timestamp() * 1000)


def detect_candle_gaps(
    candles: Sequence[Dict[str, Any]],
    interval: str,
) -> List[Tuple[int, int, int]]:
    """
    Detect missing candle intervals in a sorted list of candles.
    Returns a list of (gap_start_ms, gap_end_ms, missing_count).
    Uses calendar months for variable-length '1M' candles.
    """
    if len(candles) < 2:
        return []
    norm_iv = normalize_interval(interval)
    step_ms = _interval_to_ms(norm_iv)
    gaps: List[Tuple[int, int, int]] = []
    for idx in range(1, len(candles)):
        prev_candle, curr_candle = candles[idx - 1], candles[idx]
        prev_ts = int(prev_candle.get("timestamp", prev_candle.get("open_time")))
        curr_ts = int(curr_candle.get("timestamp", curr_candle.get("open_time")))
        if norm_iv == "1M":
            prev_month = datetime.fromtimestamp(prev_ts / 1000, tz=timezone.utc)
            curr_month = datetime.fromtimestamp(curr_ts / 1000, tz=timezone.utc)
            missing = (curr_month.year - prev_month.year) * 12 + curr_month.month - prev_month.month - 1
            if missing > 0:
                gaps.append((_month_offset(prev_ts, 1), _month_offset(curr_ts, -1), missing))
        else:
            missing = (curr_ts - prev_ts) // step_ms - 1
            if missing > 0:
                gaps.append((prev_ts + step_ms, prev_ts + missing * step_ms, missing))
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

    healed = 0
    for gap_start, gap_end, missing_count in gaps:
        try:
            gap_res = _rest.fetch_ohlcv(
                symbol=symbol,
                interval=interval,
                limit=missing_count,
                market=market,
                start_time=str(gap_start),
                end_time=str(gap_end + 1),
                timeout=timeout,
                proxy=proxy,
            )
            for c in gap_res.get("candles", []):
                ts = int(c["timestamp"])
                if gap_start <= ts <= gap_end and ts not in merged_by_ts:
                    merged_by_ts[ts] = c
                    healed += 1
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
