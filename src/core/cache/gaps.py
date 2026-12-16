"""Candle gap detection and REST backfill helpers."""

from __future__ import annotations

import time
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
from .storage import (
    _atomic_write_json,
    _cache_file_path,
    _candle_write_lock,
    _manifest_file_path,
    _read_cache_json_file,
    _read_manifest_file,
    write_historical_chunks,
)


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


def detect_price_anomalies(
    candles: Sequence[Dict[str, Any]],
    interval: str,
    jump_pct: float = 0.03,
    now_ms: Optional[int] = None,
) -> List[int]:
    """
    Detect suspicious or corrupt candles (invalid OHLC, stale unclosed candles,
    or >jump_pct discontinuity between previous close and current open).
    Returns sorted list of candle timestamps to re-fetch from REST.
    """
    if not candles:
        return []
    if now_ms is None:
        now_ms = _rest.get_server_now_ms()
    step_ms = _interval_to_ms(normalize_interval(interval))
    bad_ts: set[int] = set()

    for idx, c in enumerate(candles):
        ts = int(c.get("timestamp", c.get("open_time", 0)))
        o = float(c.get("open", 0.0))
        h = float(c.get("high", 0.0))
        l = float(c.get("low", 0.0))
        cl = float(c.get("close", 0.0))
        if o <= 0 or h <= 0 or l <= 0 or cl <= 0 or h < max(o, cl) or l > min(o, cl):
            bad_ts.add(ts)
        if not c.get("is_closed") and (now_ms - ts) >= 2 * step_ms:
            bad_ts.add(ts)
        if idx > 0:
            prev_c = candles[idx - 1]
            prev_close = float(prev_c.get("close", 0.0))
            if prev_close > 0 and o > 0 and abs(o - prev_close) / prev_close > jump_pct:
                bad_ts.add(int(prev_c.get("timestamp", prev_c.get("open_time", 0))))
                bad_ts.add(ts)

    return sorted(bad_ts)


def _heal_anomalous_candles(
    merged_by_ts: Dict[int, Dict[str, Any]],
    bad_timestamps: Sequence[int],
    symbol: str,
    interval: str,
    market: str,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> int:
    """Re-fetch anomalous timestamps from REST and replace any candles that differ."""
    if not bad_timestamps:
        return 0
    step_ms = _interval_to_ms(normalize_interval(interval))
    # Group nearby bad timestamps into contiguous ranges to minimize REST calls
    ranges: List[Tuple[int, int]] = []
    for ts in sorted(bad_timestamps):
        if not ranges or ts - ranges[-1][1] > 50 * step_ms:
            ranges.append((ts, ts))
        else:
            ranges[-1] = (ranges[-1][0], ts)

    healed = 0
    for r_start, r_end in ranges:
        try:
            count = max(1, (r_end - r_start) // step_ms + 1)
            res = _rest.fetch_ohlcv(
                symbol=symbol,
                interval=interval,
                limit=count,
                market=market,
                start_time=str(r_start),
                end_time=str(r_end + 1),
                timeout=timeout,
                proxy=proxy,
            )
            for fresh in res.get("candles", []):
                ts = int(fresh["timestamp"])
                if ts in bad_timestamps and merged_by_ts.get(ts) != fresh:
                    merged_by_ts[ts] = fresh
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
    """Scan active chunk candles (since manifest.verified_until_ts) for time gaps & price anomalies."""
    scanned = 0
    gaps_found = 0
    anomalies_found = 0
    healed_candles = 0
    repaired_files = 0

    for sym in symbols:
        for iv in intervals:
            live_path = _cache_file_path(cache_dir, market, sym, iv)
            cached = _read_cache_json_file(live_path)
            if not cached or not cached.get("candles"):
                continue
            scanned += 1
            all_candles = cached["candles"]
            manifest_path = _manifest_file_path(cache_dir, market, sym, iv)
            manifest = _read_manifest_file(manifest_path)
            verified_ts = int(manifest.get("verified_until_ts") or 0) if manifest else 0

            # Only scan candles from 1 step before verified_until_ts onward
            scan_start_idx = 0
            if verified_ts > 0:
                for idx, c in enumerate(all_candles):
                    if int(c["timestamp"]) >= verified_ts:
                        scan_start_idx = max(0, idx - 1)
                        break
            window = all_candles[scan_start_idx:]

            gaps = detect_candle_gaps(window, iv)
            bad_ts = detect_price_anomalies(window, iv)
            if gaps or bad_ts:
                gaps_found += len(gaps)
                anomalies_found += len(bad_ts)
                merged_by_ts = {int(c["timestamp"]): c for c in all_candles}
                healed = 0
                if gaps:
                    healed += _backfill_gaps_for_candles(
                        merged_by_ts, symbol=sym, interval=iv, market=market, timeout=timeout, proxy=proxy,
                    )
                if bad_ts:
                    healed += _heal_anomalous_candles(
                        merged_by_ts, bad_ts, symbol=sym, interval=iv, market=market, timeout=timeout, proxy=proxy,
                    )
                if healed > 0:
                    updated_candles = [merged_by_ts[ts] for ts in sorted(merged_by_ts)]
                    write_historical_chunks(sym, iv, market, cache_dir, updated_candles)
                    healed_candles += healed
                    repaired_files += 1
                    all_candles = updated_candles

            # Advance verified_until_ts to the newest closed candle
            closed_ts = [int(c["timestamp"]) for c in all_candles if c.get("is_closed")]
            if closed_ts and manifest_path.is_file():
                new_verified = closed_ts[-1]
                if new_verified > verified_ts:
                    with _candle_write_lock(manifest_path):
                        m = _read_manifest_file(manifest_path)
                        if m is not None and int(m.get("verified_until_ts") or 0) < new_verified:
                            m["verified_until_ts"] = new_verified
                            _atomic_write_json(manifest_path, m)

    return {
        "scanned_files": scanned,
        "gaps_found": gaps_found,
        "anomalies_found": anomalies_found,
        "repaired_files": repaired_files,
        "healed_candles": healed_candles,
    }
