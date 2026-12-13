"""Shared helpers for MCP tool implementations."""

from __future__ import annotations

import concurrent.futures
from itertools import islice
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

from core.cache import (
    _load_interactive_state,
    detect_candle_gaps,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
    sync_ratio_to_cache,
)
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol
from core.cache.storage import _slice_result
from core.cache.sync import repair_cached_ohlcv

VALID_MARKETS = ("futures", "spot")
CLOSED_ONLY_PROPERTY = {
    "type": "boolean",
    "description": "Use only closed candles. Apply candle limits after filtering.",
    "default": False,
}


def resolve_closed_only(args: Dict[str, Any]) -> bool:
    closed_only = args.get("closed_only", False)
    if not isinstance(closed_only, bool):
        raise ValueError("'closed_only' must be a boolean.")
    return closed_only


def candle_window(data: Dict[str, Any], limit: int, closed_only: bool) -> List[Dict[str, Any]]:
    candles = data["candles"]
    if closed_only:
        # The cache reader supplies the full history in this mode so an open candle
        # cannot take the place of an older closed candle within the requested limit.
        selected = list(islice((c for c in reversed(candles) if c.get("is_closed") is True), limit))
        selected.reverse()
        return selected
    return candles if len(candles) <= limit else candles[-limit:]


def candle_quality(data: Dict[str, Any], candles: List[Dict[str, Any]], interval: str) -> Dict[str, Any]:
    gaps = detect_candle_gaps(candles, interval)
    tail_count = len(candles)
    if gaps:
        last_gap_end = gaps[-1][1]
        tail_count = sum(int(c.get("timestamp", c.get("open_time"))) > last_gap_end for c in candles)
    return {
        "status": "gapped" if gaps else ("continuous" if candles else "empty"),
        "fetched_at_utc": data["meta"].get("fetched_at_utc"),
        "missing_candle_count": sum(count for _, _, count in gaps),
        "gaps": [
            {"start_time_ms": start, "end_time_ms": end, "missing_count": count}
            for start, end, count in gaps
        ],
        "contiguous_tail_count": tail_count,
        "latest_candle_closed": candles[-1].get("is_closed") if candles else None,
    }


def load_state(cache_dir: str = DEFAULT_CACHE_DIR) -> Dict[str, Any]:
    """Load persisted interactive state without requiring CLI args."""
    dummy_args = SimpleNamespace(market="futures", intervals=None)
    return _load_interactive_state(cache_dir, dummy_args, market_explicit=False)


def resolve_market(args: Dict[str, Any], state: Dict[str, Any]) -> str:
    """Resolve and validate market ('futures' or 'spot') from tool args or saved state."""
    raw = str(args.get("market") or state.get("market") or "futures").strip().lower()
    if raw not in VALID_MARKETS:
        raise ValueError(f"Unsupported market '{raw}'. Must be one of: {', '.join(VALID_MARKETS)}.")
    return raw


def read_cached_pair(
    *,
    symbol: str,
    interval: str,
    market: str,
    limit: Optional[int],
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: Optional[int] = None,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Read both pairs, optionally repairing the Binance source candles first."""
    norm_sym = normalize_symbol(symbol)
    norm_iv = normalize_interval(interval)
    usdt_res = read_analysis_series(
        symbol=norm_sym,
        interval=norm_iv,
        market=market,
        cache_dir=cache_dir,
        limit=limit,
        timeout=timeout,
        proxy=proxy,
    )
    if norm_sym == "BTCUSDT":
        btc_res: Optional[Dict[str, Any]] = None
    else:
        btc_res = read_cached_ratio_ohlcv(
            numerator=norm_sym,
            denominator="BTCUSDT",
            interval=norm_iv,
            market=market,
            cache_dir=cache_dir,
            limit=limit,
        )
        rebuild = btc_res is None or (timeout is not None and (
            not btc_res["candles"] or bool(detect_candle_gaps(btc_res["candles"], norm_iv))
        ))
        if rebuild and usdt_res and usdt_res["candles"]:
            if timeout is not None:
                read_analysis_series(
                    symbol="BTCUSDT", interval=norm_iv, market=market, cache_dir=cache_dir,
                    limit=limit, timeout=timeout, proxy=proxy,
                )
            try:
                if sync_ratio_to_cache(norm_sym, "BTCUSDT", norm_iv, market, cache_dir):
                    btc_res = read_cached_ratio_ohlcv(norm_sym, "BTCUSDT", norm_iv, market, cache_dir, limit)
            except OSError:
                # A cache write failure leaves the existing ratio available.
                pass
    return {"coin_usdt": usdt_res, "coin_btc": btc_res}


def read_analysis_series(
    *, symbol: str, interval: str, market: str, cache_dir: str,
    limit: Optional[int] = None, timeout: Optional[int] = None, proxy: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if timeout is None:
        return read_cached_ohlcv(symbol, interval, market=market, cache_dir=cache_dir, limit=limit)
    result = read_cached_ohlcv(symbol, interval, market=market, cache_dir=cache_dir)
    if result and detect_candle_gaps(result["candles"], interval):
        try:
            result = repair_cached_ohlcv(result, symbol, interval, market, cache_dir, timeout, proxy)
        except OSError:
            # The cached series can still be returned with its existing gap report.
            pass
    return _slice_result(result, limit) if result is not None and limit else result


def read_analysis_intervals(
    *,
    symbol: str,
    intervals: Sequence[str],
    market: str,
    cache_dir: str,
    btcpair: bool = False,
    usdtpair: bool = True,
    limits: Optional[Dict[str, Optional[int]]] = None,
    timeout: Optional[int] = None,
    proxy: Optional[str] = None,
    max_workers: int = 4,
) -> Dict[str, Any]:
    """Read (and repair gapped) series across multiple timeframes concurrently when >1 interval."""
    norm_sym = normalize_symbol(symbol)
    unique_ivs = list(dict.fromkeys(intervals))

    def _read_one(iv: str) -> Any:
        lim = limits.get(iv) if limits is not None else None
        if btcpair and norm_sym != "BTCUSDT":
            return read_cached_pair(
                symbol=norm_sym,
                interval=iv,
                market=market,
                limit=lim,
                cache_dir=cache_dir,
                timeout=timeout,
                proxy=proxy,
            )
        if btcpair:
            return {
                "coin_usdt": read_analysis_series(
                    symbol=norm_sym,
                    interval=iv,
                    market=market,
                    cache_dir=cache_dir,
                    limit=lim,
                    timeout=timeout,
                    proxy=proxy,
                ),
                "coin_btc": None,
            }
        if usdtpair:
            return {
                "coin_usdt": read_analysis_series(
                    symbol=norm_sym,
                    interval=iv,
                    market=market,
                    cache_dir=cache_dir,
                    limit=lim,
                    timeout=timeout,
                    proxy=proxy,
                )
            }
        return {}

    if len(unique_ivs) <= 1 or timeout is None:
        return {iv: _read_one(iv) for iv in unique_ivs}

    workers = min(max_workers, len(unique_ivs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ohlcv-mcp-repair") as pool:
        futures = {iv: pool.submit(_read_one, iv) for iv in unique_ivs}
        return {iv: futures[iv].result() for iv in unique_ivs}
