"""Resumable deep historical OHLCV backfill engine (hybrid archive + REST)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.config import (
    DEFAULT_CACHE_DIR,
    _interval_to_ms,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
)
from network.archive import fetch_archive_month, iter_months_backward
from network.rest import iter_historical_klines_backward
from .storage import (
    _manifest_file_path,
    _read_manifest_file,
    read_cached_meta,
    read_cached_ohlcv,
    write_historical_chunks,
)

# Earliest reasonable crypto kline timestamp on Binance (2017-01-01T00:00:00Z)
BINANCE_EPOCH_MS = 1_483_228_800_000

_ACTIVE_BACKFILLS_LOCK = threading.Lock()
_ACTIVE_BACKFILLS: set[Tuple[str, str, str]] = set()


def is_backfill_active(market: str, symbol: str, interval: str) -> bool:
    """Return True if a historical backfill is currently running for (market, symbol, interval)."""
    key = (market.strip().lower(), normalize_symbol(symbol), normalize_interval(interval))
    with _ACTIVE_BACKFILLS_LOCK:
        return key in _ACTIVE_BACKFILLS


def resolve_history_target_ms(depth_spec: str, now_ms: Optional[int] = None) -> Optional[int]:
    """
    Convert a history depth preset ('30d', '6m', '1y', '3y', 'max', or ISO date)
    into a target start timestamp in UTC milliseconds. Returns None for candle-count-only limits.
    """
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    spec = str(depth_spec).strip().lower()
    if spec in ("max", "all", "0", "unlimited"):
        return BINANCE_EPOCH_MS
    presets_days = {
        "7d": 7,
        "30d": 30,
        "1m": 30,
        "90d": 90,
        "3m": 90,
        "180d": 180,
        "6m": 180,
        "1y": 365,
        "2y": 730,
        "3y": 1095,
        "5y": 1825,
    }
    if spec in presets_days:
        return now_ms - presets_days[spec] * 86_400_000
    # Try ISO date (e.g. '2022-01-01')
    try:
        dt = datetime.fromisoformat(str(depth_spec).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return None


@dataclass
class BackfillProgress:
    symbol: str
    interval: str
    market: str
    target_start_ms: int
    end_ms: int
    fetched_candles: int = 0
    earliest_ts: Optional[int] = None
    source: str = "init"
    weight_used: int = 0
    done: bool = False
    cancelled: bool = False
    error: Optional[str] = None
    started_at: float = field(default_factory=time.monotonic)

    def pct(self) -> float:
        if self.done:
            return 100.0
        if self.earliest_ts is None or self.end_ms <= self.target_start_ms:
            return 0.0
        covered = max(0, self.end_ms - self.earliest_ts)
        total = max(1, self.end_ms - self.target_start_ms)
        return min(99.9, (covered / total) * 100.0)


def backfill_symbol_history(
    symbol: str,
    interval: str,
    market: str = "futures",
    target_start_ms: int = BINANCE_EPOCH_MS,
    cache_dir: str = DEFAULT_CACHE_DIR,
    use_archive: bool = True,
    compress: bool = True,
    timeout: int = 15,
    proxy: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[BackfillProgress], None]] = None,
) -> BackfillProgress:
    """
    Backfill historical candles backward from the current earliest cached candle
    (or now) down to `target_start_ms`, flushing incrementally to partitioned chunks.
    """
    norm_sym = normalize_symbol(symbol)
    norm_iv = normalize_interval(interval)
    mkt = market.strip().lower()
    now_ms = int(time.time() * 1000)

    # Determine starting cursor (resume from earliest existing candle if any)
    manifest = _read_manifest_file(_manifest_file_path(cache_dir, mkt, norm_sym, norm_iv))
    earliest_existing: Optional[int] = None
    if manifest and manifest.get("earliest_ts") is not None:
        earliest_existing = int(manifest["earliest_ts"])
    else:
        existing = read_cached_ohlcv(norm_sym, norm_iv, market=mkt, cache_dir=cache_dir)
        if existing and existing.get("candles"):
            earliest_existing = int(existing["candles"][0]["timestamp"])

    cursor_end = (earliest_existing - 1) if earliest_existing is not None else now_ms
    progress = BackfillProgress(
        symbol=norm_sym,
        interval=norm_iv,
        market=mkt,
        target_start_ms=target_start_ms,
        end_ms=cursor_end,
        earliest_ts=earliest_existing,
    )

    if earliest_existing is not None and earliest_existing <= target_start_ms:
        progress.done = True
        if on_progress:
            on_progress(progress)
        return progress

    def _emit(src: str, weight: int = 0) -> None:
        progress.source = src
        if weight:
            progress.weight_used = weight
        if on_progress:
            on_progress(progress)

    key = (mkt, norm_sym, norm_iv)
    with _ACTIVE_BACKFILLS_LOCK:
        _ACTIVE_BACKFILLS.add(key)

    try:
        # Phase 1: Try data.binance.vision monthly archives for completed past months (0 API weight)
        rest_cursor_end = cursor_end
        newest_archived_ts: Optional[int] = None
        if use_archive and cursor_end > target_start_ms:
            months = iter_months_backward(target_start_ms, cursor_end)
            for year, month in months:
                if cancel_event is not None and cancel_event.is_set():
                    progress.cancelled = True
                    _emit("cancelled")
                    return progress

                month_candles = fetch_archive_month(
                    norm_sym, norm_iv, year, month, market=mkt, timeout=timeout, proxy=proxy,
                )
                if not month_candles:
                    continue

                # Only keep candles in [target_start_ms, cursor_end]
                filtered = [
                    c for c in month_candles
                    if target_start_ms <= int(c["timestamp"]) <= cursor_end
                ]
                if filtered:
                    write_historical_chunks(
                        norm_sym, norm_iv, mkt, cache_dir, filtered,
                        compress=compress,
                    )
                    progress.fetched_candles += len(filtered)
                    m_first = int(filtered[0]["timestamp"])
                    m_last = int(filtered[-1]["timestamp"])
                    if progress.earliest_ts is None or m_first < progress.earliest_ts:
                        progress.earliest_ts = m_first
                    if newest_archived_ts is None or m_last > newest_archived_ts:
                        newest_archived_ts = m_last
                    _emit(f"archive {year:04d}-{month:02d}")

            # Bridge any gap between the newest archived candle and earliest_existing (or now) via REST.
            if newest_archived_ts is not None:
                rest_start_ms = max(target_start_ms, newest_archived_ts + 1)
            else:
                rest_start_ms = target_start_ms
        else:
            rest_start_ms = target_start_ms

        # Phase 2: REST backward pagination for current month (or full range if archives disabled/unavailable)
        if rest_cursor_end >= rest_start_ms:
            buffer: List[Dict[str, Any]] = []
            try:
                for batch, _endpoint, weight in iter_historical_klines_backward(
                    norm_sym,
                    norm_iv,
                    market=mkt,
                    start_ms=rest_start_ms,
                    end_ms=rest_cursor_end,
                    batch_limit=1000,
                    timeout=timeout,
                    proxy=proxy,
                    cancel_event=cancel_event,
                ):
                    buffer.extend(batch)
                    progress.fetched_candles += len(batch)
                    b_first = int(batch[0]["timestamp"])
                    if progress.earliest_ts is None or b_first < progress.earliest_ts:
                        progress.earliest_ts = b_first
                    _emit("rest", weight=weight)

                    # Flush every 5,000 candles to keep RAM bounded
                    if len(buffer) >= 5000:
                        write_historical_chunks(
                            norm_sym, norm_iv, mkt, cache_dir, buffer,
                            compress=compress,
                        )
                        buffer.clear()
            finally:
                if buffer:
                    write_historical_chunks(
                        norm_sym, norm_iv, mkt, cache_dir, buffer,
                        compress=compress,
                    )
                    buffer.clear()

        if cancel_event is not None and cancel_event.is_set():
            progress.cancelled = True
            _emit("cancelled")
            return progress

        progress.done = True
        _emit("done")
        return progress
    except Exception as exc:
        progress.error = str(exc)
        _emit("error")
        return progress
    finally:
        with _ACTIVE_BACKFILLS_LOCK:
            _ACTIVE_BACKFILLS.discard(key)
