"""Shared helpers for MCP tool implementations."""

from __future__ import annotations

import concurrent.futures
from itertools import islice
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.cache import (
    _load_interactive_state,
    detect_candle_gaps,
    read_cached_ohlcv,
)
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol, parse_time_to_ms
from core.exchanges import (
    VALID_EXCHANGES,
    VALID_MARKETS,
    resolve_exchange_and_market,
    supports_ratio,
)
from network.rest import _compute_ratio_result
from network.websocket.sync_manager import get_active_bg
from core.cache.storage import _slice_result

CLOSED_ONLY_PROPERTY = {
    "type": "boolean",
    "description": "Use only closed candles. Apply candle limits after filtering.",
    "default": False,
}
EXCHANGE_PROPERTY = {
    "type": "string",
    "enum": list(VALID_EXCHANGES),
    "description": "Data exchange/source ('binance' or 'cryptocap'). Auto-detected from symbol when omitted.",
}
MARKET_PROPERTY = {
    "type": "string",
    "enum": list(VALID_MARKETS),
    "description": "Market type ('futures', 'spot' for Binance; 'macro' for CRYPTOCAP). Auto-detected when omitted.",
}
START_TIME_PROPERTY = {
    "type": ["string", "integer"],
    "description": (
        "Inclusive earliest candle opening time. Use an ISO-8601 date or datetime, "
        "or Unix seconds or milliseconds. Dates start at midnight UTC."
    ),
}
END_TIME_PROPERTY = {
    "type": ["string", "integer"],
    "description": (
        "Inclusive latest candle opening time. Use an ISO-8601 date or datetime, "
        "or Unix seconds or milliseconds. A date includes the entire UTC day."
    ),
}


def parse_time_bound(args: Dict[str, Any], key: str) -> Optional[int]:
    """Parse 'start_time' or 'end_time' into inclusive UTC milliseconds."""
    value = args.get(key)
    if value is None:
        return None
    if type(value) not in (str, int):
        raise ValueError(f"'{key}' must be an ISO-8601 string or a Unix timestamp.")
    text = str(value).strip()
    timestamp = parse_time_to_ms(text)
    if timestamp is None:
        raise ValueError(f"'{key}' cannot be empty.")
    if key == "end_time" and len(text) == 10 and text[4] == text[7] == "-":
        timestamp += 86_400_000 - 1
    return timestamp


def parse_time_range(args: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """Parse and validate (start_ms, end_ms) from tool/API args."""
    start_ms = parse_time_bound(args, "start_time")
    end_ms = parse_time_bound(args, "end_time")
    if start_ms is not None and end_ms is not None and start_ms > end_ms:
        raise ValueError("'start_time' must be at or before 'end_time'.")
    return start_ms, end_ms


def filter_candles_by_time(
    candles: List[Dict[str, Any]],
    start_ms: Optional[int],
    end_ms: Optional[int],
) -> List[Dict[str, Any]]:
    if start_ms is None and end_ms is None:
        return candles
    return [
        c for c in candles
        if (start_ms is None or int(c.get("timestamp", c.get("open_time"))) >= start_ms)
        and (end_ms is None or int(c.get("timestamp", c.get("open_time"))) <= end_ms)
    ]


def resolve_closed_only(args: Dict[str, Any]) -> bool:
    closed_only = args.get("closed_only", False)
    if not isinstance(closed_only, bool):
        raise ValueError("'closed_only' must be a boolean.")
    return closed_only


def candle_window(
    data: Dict[str, Any],
    limit: int,
    closed_only: bool,
    from_start: bool = False,
) -> List[Dict[str, Any]]:
    candles = data["candles"]
    if closed_only:
        if from_start:
            return list(islice((c for c in candles if c.get("is_closed") is True), limit))
        # The cache reader supplies the full history in this mode so an open candle
        # cannot take the place of an older closed candle within the requested limit.
        selected = list(islice((c for c in reversed(candles) if c.get("is_closed") is True), limit))
        selected.reverse()
        return selected
    if len(candles) <= limit:
        return candles
    return candles[:limit] if from_start else candles[-limit:]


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


def resolve_exchange_market(
    args: Dict[str, Any],
    state: Dict[str, Any],
    symbol: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve and validate `(exchange, market)` from tool args, symbol, and saved state."""
    return resolve_exchange_and_market(
        symbol,
        exchange=args.get("exchange"),
        market=args.get("market"),
        default_market=str(state.get("market") or "futures"),
    )


def resolve_market(args: Dict[str, Any], state: Dict[str, Any], symbol: Optional[str] = None) -> str:
    """Resolve and validate market from tool args, symbol, or saved state."""
    _, market = resolve_exchange_market(args, state, symbol=symbol)
    return market


def read_cached_pair(
    *,
    symbol: str,
    interval: str,
    market: str,
    limit: Optional[int],
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: Optional[int] = None,
    proxy: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """Read both pairs, optionally slicing by custom time range."""
    norm_sym = normalize_symbol(symbol)
    norm_iv = normalize_interval(interval)
    bounded = start_time is not None or end_time is not None
    usdt_res = read_analysis_series(
        symbol=norm_sym,
        interval=norm_iv,
        market=market,
        cache_dir=cache_dir,
        limit=limit,
        timeout=timeout,
        proxy=proxy,
        start_time=start_time,
        end_time=end_time,
    )
    if norm_sym == "BTCUSDT" or not supports_ratio(market):
        btc_res: Optional[Dict[str, Any]] = None
    else:
        bg = get_active_bg()
        btc_res = (
            bg.get_live_ratio_candles(market, norm_sym, "BTCUSDT", norm_iv, limit=limit)
            if bg is not None and bg.running and not bounded
            else None
        )
        if btc_res is not None and limit is not None and len(btc_res.get("candles", [])) < limit:
            btc_res = None
        if btc_res is None and usdt_res and usdt_res["candles"]:
            den_res = read_analysis_series(
                symbol="BTCUSDT", interval=norm_iv, market=market, cache_dir=cache_dir,
                limit=limit, timeout=timeout, proxy=proxy,
                start_time=start_time, end_time=end_time,
            )
            if den_res and den_res["candles"]:
                btc_res = _compute_ratio_result(usdt_res, den_res)
                if limit is not None and limit > 0 and len(btc_res["candles"]) > limit:
                    if start_time is not None:
                        btc_res = {**btc_res, "candles": btc_res["candles"][:limit]}
                    else:
                        btc_res = _slice_result(btc_res, limit)
    return {"coin_usdt": usdt_res, "coin_btc": btc_res}


def read_analysis_series(
    *, symbol: str, interval: str, market: str, cache_dir: str,
    limit: Optional[int] = None, timeout: Optional[int] = None, proxy: Optional[str] = None,
    start_time: Optional[str] = None, end_time: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    bounded = start_time is not None or end_time is not None
    if not bounded:
        bg = get_active_bg()
        if bg is not None and bg.running:
            live = bg.get_live_candles(market, symbol, interval, limit=limit)
            if live is not None and (limit is None or len(live.get("candles", [])) >= limit):
                return live
    return read_cached_ohlcv(
        symbol, interval, market=market, cache_dir=cache_dir, limit=limit,
        start_time=start_time, end_time=end_time,
    )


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
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """Read series across multiple timeframes concurrently when >1 interval."""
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
                start_time=start_time,
                end_time=end_time,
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
                    start_time=start_time,
                    end_time=end_time,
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
                    start_time=start_time,
                    end_time=end_time,
                )
            }
        return {}

    if len(unique_ivs) <= 1 or timeout is None:
        return {iv: _read_one(iv) for iv in unique_ivs}

    workers = min(max_workers, len(unique_ivs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ohlcv-mcp-repair") as pool:
        futures = {iv: pool.submit(_read_one, iv) for iv in unique_ivs}
        return {iv: futures[iv].result() for iv in unique_ivs}
