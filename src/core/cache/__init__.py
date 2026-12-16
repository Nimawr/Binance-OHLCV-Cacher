"""Local JSON cache, incremental delta sync, ratio caching, and watchlist state package."""

from __future__ import annotations

from .backfill import (
    BINANCE_EPOCH_MS,
    BackfillProgress,
    backfill_symbol_history,
    resolve_history_target_ms,
)
from .cleanup import cleanup_orphaned_cache, format_bytes, get_cache_stats, get_current_rss_bytes, get_historical_inventory, prune_history_before
from .gaps import _backfill_gaps_for_candles, detect_candle_gaps, detect_price_anomalies, repair_watchlist_gaps
from .state import (
    _discover_cached_symbols,
    _load_interactive_state,
    _save_interactive_state,
    _watchlist_file_path,
)
from .storage import (
    _atomic_write_json,
    _cache_file_path,
    _ratio_cache_file_path,
    _read_cache_json_file,
    _slice_result,
    read_cached_meta,
    read_cached_ohlcv,
    read_cached_ratio_meta,
    read_cached_ratio_ohlcv,
    append_closed_candles_to_chunk,
    get_series_history_info,
    write_historical_chunks,
)
from .sync import (
    _get_ohlcv_smart,
    fetch_bundle_ohlcv,
    fetch_ratio_ohlcv,
    sync_ohlcv_to_cache,
    sync_ratio_to_cache,
    sync_watchlist,
)

__all__ = [
    "_atomic_write_json",
    "_backfill_gaps_for_candles",
    "_cache_file_path",
    "_discover_cached_symbols",
    "_get_ohlcv_smart",
    "_load_interactive_state",
    "_ratio_cache_file_path",
    "_read_cache_json_file",
    "_save_interactive_state",
    "_slice_result",
    "_watchlist_file_path",
    "cleanup_orphaned_cache",
    "detect_candle_gaps",
    "detect_price_anomalies",
    "fetch_bundle_ohlcv",
    "fetch_ratio_ohlcv",
    "format_bytes",
    "get_cache_stats",
    "get_current_rss_bytes",
    "get_historical_inventory",
    "get_series_history_info",
    "prune_history_before",
    "backfill_symbol_history",
    "resolve_history_target_ms",
    "BackfillProgress",
    "BINANCE_EPOCH_MS",
    "write_historical_chunks",
    "append_closed_candles_to_chunk",
    "read_cached_meta",
    "read_cached_ohlcv",
    "read_cached_ratio_meta",
    "read_cached_ratio_ohlcv",
    "repair_watchlist_gaps",
    "sync_ohlcv_to_cache",
    "sync_ratio_to_cache",
    "sync_watchlist",
]
