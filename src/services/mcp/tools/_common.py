"""Shared helpers for MCP tool implementations."""

from __future__ import annotations

import concurrent.futures
from datetime import datetime, timezone
from itertools import islice
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.cache import (
    _load_interactive_state,
    detect_candle_gaps,
    read_cached_ohlcv,
)
from core.config import (
    DEFAULT_CACHE_DIR,
    _interval_to_ms,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
    parse_time_to_ms,
)
from core.exchanges import (
    VALID_EXCHANGES,
    VALID_MARKETS,
    resolve_exchange_and_market,
    supports_ratio,
)
from network.rest import _compute_ratio_result
from network.websocket.sync_manager import get_active_bg
from core.cache.storage import _result_with_candles, _slice_result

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
AS_OF_PROPERTY = {
    "type": ["string", "integer"],
    "description": (
        "Optional point-in-time replay cutoff (ISO-8601 date/datetime or Unix seconds/ms). "
        "Excludes all candle data after 'as_of', reconstructs unclosed higher-timeframe bars "
        "from cached 1m candles within [bucket_open, as_of], and never triggers live fetches."
    ),
}


def parse_time_bound(args: Dict[str, Any], key: str) -> Optional[int]:
    """Parse 'start_time', 'end_time', or 'as_of' into inclusive UTC milliseconds."""
    value = args.get(key)
    if value is None:
        return None
    if type(value) not in (str, int):
        raise ValueError(f"'{key}' must be an ISO-8601 string or a Unix timestamp.")
    text = str(value).strip()
    if not text:
        if key == "as_of":
            return None
        raise ValueError(f"'{key}' cannot be empty.")
    timestamp = parse_time_to_ms(text)
    if timestamp is None:
        raise ValueError(f"'{key}' cannot be empty.")
    if key in ("end_time", "as_of") and len(text) == 10 and text[4] == text[7] == "-":
        timestamp += 86_400_000 - 1
    return timestamp


def parse_as_of(args: Dict[str, Any]) -> Optional[int]:
    """Parse optional 'as_of' replay cutoff into inclusive UTC milliseconds.

    'as_of' (replay mode) cannot be combined with 'start_time' or 'end_time' (range mode).
    """
    as_of_ms = parse_time_bound(args, "as_of")
    if as_of_ms is not None and (
        parse_time_bound(args, "start_time") is not None
        or parse_time_bound(args, "end_time") is not None
    ):
        raise ValueError("'as_of' cannot be combined with 'start_time' or 'end_time'.")
    return as_of_ms


def _bar_close_ms(open_ms: int, interval: str) -> int:
    """Return inclusive close timestamp (UTC ms) of a bar opening at `open_ms`."""
    norm_iv = normalize_interval(interval)
    if norm_iv == "1M":
        dt = datetime.fromtimestamp(open_ms / 1000, tz=timezone.utc)
        year, month_idx = divmod(dt.year * 12 + dt.month, 12)
        next_open = int(datetime(year, month_idx + 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        return next_open - 1
    return open_ms + _interval_to_ms(norm_iv) - 1


def _bucket_open_ms(as_of_ms: int, interval: str, last_closed_open_ms: Optional[int] = None) -> int:
    """Return opening timestamp (UTC ms) of the active bar containing `as_of_ms`."""
    norm_iv = normalize_interval(interval)
    if norm_iv == "1M":
        dt = datetime.fromtimestamp(as_of_ms / 1000, tz=timezone.utc)
        return int(datetime(dt.year, dt.month, 1, tzinfo=timezone.utc).timestamp() * 1000)
    if norm_iv == "1w":
        dt = datetime.fromtimestamp(as_of_ms / 1000, tz=timezone.utc)
        monday = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
        return int(monday.timestamp() * 1000) - dt.weekday() * 86_400_000
    step_ms = _interval_to_ms(norm_iv)
    if norm_iv == "3d" and last_closed_open_ms is not None:
        if as_of_ms <= last_closed_open_ms:
            return last_closed_open_ms
        return last_closed_open_ms + ((as_of_ms - last_closed_open_ms) // step_ms) * step_ms
    return (as_of_ms // step_ms) * step_ms


def _synthesize_forming_bar(
    bucket_open: int,
    bucket_1m: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build an unclosed HTF bar strictly from cached 1m candles inside [bucket_open, as_of]."""
    return {
        "timestamp": bucket_open,
        "datetime_utc": ms_to_iso(bucket_open),
        "open": float(bucket_1m[0]["open"]),
        "high": max(float(c["high"]) for c in bucket_1m),
        "low": min(float(c["low"]) for c in bucket_1m),
        "close": float(bucket_1m[-1]["close"]),
        "volume": sum(float(c.get("volume", 0.0)) for c in bucket_1m),
        "quote_volume": sum(float(c.get("quote_volume", 0.0)) for c in bucket_1m),
        "trades": sum(int(c.get("trades", 0)) for c in bucket_1m),
        "is_closed": False,
    }


def _load_1m_range(
    symbol: str,
    market: str,
    cache_dir: str,
    start_ms: int,
    end_ms: int,
) -> List[Dict[str, Any]]:
    """Read and sort cached 1m candles within [start_ms, end_ms]."""
    raw_1m = read_cached_ohlcv(
        symbol, "1m", market=market, cache_dir=cache_dir,
        start_time=str(start_ms), end_time=str(end_ms),
    )
    candles = [
        c for c in (raw_1m.get("candles", []) if raw_1m else [])
        if start_ms <= int(c.get("timestamp", c.get("open_time"))) <= end_ms
    ]
    candles.sort(key=lambda c: int(c.get("timestamp", c.get("open_time"))))
    return candles


def _apply_as_of_to_result(
    res: Optional[Dict[str, Any]],
    *,
    symbol: str,
    interval: str,
    market: str,
    cache_dir: str,
    as_of_ms: int,
    limit: Optional[int] = None,
    prefetched_1m: Optional[Tuple[int, int, List[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    """Slice candles strictly to `as_of_ms` and synthesize an active forming HTF bar from 1m data."""
    norm_iv = normalize_interval(interval)
    step_ms = _interval_to_ms(norm_iv)

    completed: List[Dict[str, Any]] = []
    if res is not None:
        for c in res.get("candles", []):
            ts = int(c.get("timestamp", c.get("open_time")))
            if ts > as_of_ms:
                continue
            close_ms = _bar_close_ms(ts, norm_iv)
            if norm_iv in ("1s", "1m"):
                copy_c = dict(c)
                copy_c["is_closed"] = close_ms <= as_of_ms
                completed.append(copy_c)
            elif close_ms <= as_of_ms:
                copy_c = dict(c)
                copy_c["is_closed"] = True
                completed.append(copy_c)

    if norm_iv not in ("1s", "1m") and step_ms > 60_000:
        last_closed_open = (
            int(completed[-1].get("timestamp", completed[-1].get("open_time")))
            if completed else None
        )
        bucket_open = _bucket_open_ms(as_of_ms, norm_iv, last_closed_open_ms=last_closed_open)
        if bucket_open <= as_of_ms and (last_closed_open is None or bucket_open > last_closed_open):
            # Only synthesize if 1m cached candles exist in [bucket_open, as_of_ms].
            if prefetched_1m is not None and prefetched_1m[0] <= bucket_open and prefetched_1m[1] >= as_of_ms:
                bucket_1m = [
                    c for c in prefetched_1m[2]
                    if bucket_open <= int(c.get("timestamp", c.get("open_time"))) <= as_of_ms
                ]
            else:
                bucket_1m = _load_1m_range(symbol, market, cache_dir, bucket_open, as_of_ms)
            if bucket_1m:
                completed.append(_synthesize_forming_bar(bucket_open, bucket_1m))

    if limit is not None and limit > 0 and len(completed) > limit:
        completed = completed[-limit:]

    if res is None:
        if not completed:
            return None
        base_meta: Dict[str, Any] = {
            "market": market.strip().lower(),
            "symbol": normalize_symbol(symbol),
            "interval": norm_iv,
            "fetched_at_utc": None,
        }
        res = {"meta": base_meta, "candles": []}

    out = _result_with_candles(res, completed)
    out["meta"]["as_of_utc"] = ms_to_iso(as_of_ms)
    return out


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
    as_of_ms: Optional[int] = None,
    prefetched_1m_map: Optional[Dict[str, Tuple[int, int, List[Dict[str, Any]]]]] = None,
) -> Dict[str, Any]:
    """Read both pairs, optionally slicing by custom time range or point-in-time `as_of_ms`."""
    norm_sym = normalize_symbol(symbol)
    norm_iv = normalize_interval(interval)
    bounded = start_time is not None or end_time is not None or as_of_ms is not None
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
        as_of_ms=as_of_ms,
        prefetched_1m=prefetched_1m_map.get(norm_sym) if prefetched_1m_map else None,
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
                start_time=start_time, end_time=end_time, as_of_ms=as_of_ms,
                prefetched_1m=prefetched_1m_map.get("BTCUSDT") if prefetched_1m_map else None,
            )
            if den_res and den_res["candles"]:
                btc_res = _compute_ratio_result(usdt_res, den_res)
                if as_of_ms is not None:
                    btc_res["meta"]["as_of_utc"] = ms_to_iso(as_of_ms)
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
    as_of_ms: Optional[int] = None,
    prefetched_1m: Optional[Tuple[int, int, List[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    bounded = start_time is not None or end_time is not None or as_of_ms is not None
    if not bounded:
        bg = get_active_bg()
        if bg is not None and bg.running:
            live = bg.get_live_candles(market, symbol, interval, limit=limit)
            if live is not None and (limit is None or len(live.get("candles", [])) >= limit):
                return live
    if as_of_ms is None:
        return read_cached_ohlcv(
            symbol, interval, market=market, cache_dir=cache_dir, limit=limit,
            start_time=start_time, end_time=end_time,
        )
    # Point-in-time replay: never touch live cache or trigger remote fetches.
    if start_time is not None or end_time is not None:
        raise ValueError("'as_of' cannot be combined with 'start_time' or 'end_time'.")
    read_limit = (limit + 1) if (limit is not None and limit > 0) else None
    raw = read_cached_ohlcv(
        symbol, interval, market=market, cache_dir=cache_dir,
        limit=read_limit,
        end_time=str(as_of_ms),
    )
    return _apply_as_of_to_result(
        raw,
        symbol=symbol,
        interval=interval,
        market=market,
        cache_dir=cache_dir,
        as_of_ms=as_of_ms,
        limit=limit,
        prefetched_1m=prefetched_1m,
    )


def _prefetch_1m_map(
    *,
    symbol: str,
    intervals: Sequence[str],
    market: str,
    cache_dir: str,
    as_of_ms: int,
    start_time: Optional[str],
    end_time: Optional[str],
    btcpair: bool,
) -> Dict[str, Tuple[int, int, List[Dict[str, Any]]]]:
    """Preload a single shared 1m range per symbol for multi-timeframe as_of replay."""
    htf_ivs = [
        normalize_interval(iv)
        for iv in intervals
        if normalize_interval(iv) not in ("1s", "1m") and _interval_to_ms(normalize_interval(iv)) > 60_000
    ]
    if len(htf_ivs) <= 1:
        return {}
    end_ms = parse_time_to_ms(end_time) if end_time is not None else None
    eff_end_ms = min(end_ms, as_of_ms) if end_ms is not None else as_of_ms
    start_ms = parse_time_to_ms(start_time) if start_time is not None else None
    min_open = min(_bucket_open_ms(as_of_ms, iv) for iv in htf_ivs)
    if "3d" in htf_ivs:
        # 3d buckets depend on the last closed candle anchor; pad by one 3d step.
        min_open -= _interval_to_ms("3d")
    if start_ms is not None and min_open < start_ms:
        min_open = start_ms
    if min_open > eff_end_ms:
        return {}
    symbols = [normalize_symbol(symbol)]
    if btcpair and symbols[0] != "BTCUSDT":
        symbols.append("BTCUSDT")
    out: Dict[str, Tuple[int, int, List[Dict[str, Any]]]] = {}
    for sym in symbols:
        out[sym] = (min_open, eff_end_ms, _load_1m_range(sym, market, cache_dir, min_open, eff_end_ms))
    return out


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
    as_of_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Read series across multiple timeframes concurrently when >1 interval."""
    norm_sym = normalize_symbol(symbol)
    unique_ivs = list(dict.fromkeys(intervals))
    prefetched_1m_map: Dict[str, Tuple[int, int, List[Dict[str, Any]]]] = {}
    if as_of_ms is not None and len(unique_ivs) > 1 and (usdtpair or btcpair):
        prefetched_1m_map = _prefetch_1m_map(
            symbol=norm_sym,
            intervals=unique_ivs,
            market=market,
            cache_dir=cache_dir,
            as_of_ms=as_of_ms,
            start_time=start_time,
            end_time=end_time,
            btcpair=btcpair,
        )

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
                as_of_ms=as_of_ms,
                prefetched_1m_map=prefetched_1m_map or None,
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
                    as_of_ms=as_of_ms,
                    prefetched_1m=prefetched_1m_map.get(norm_sym),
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
                    as_of_ms=as_of_ms,
                    prefetched_1m=prefetched_1m_map.get(norm_sym),
                )
            }
        return {}

    if len(unique_ivs) <= 1:
        return {iv: _read_one(iv) for iv in unique_ivs}

    workers = min(max_workers, len(unique_ivs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ohlcv-mcp-repair") as pool:
        futures = {iv: pool.submit(_read_one, iv) for iv in unique_ivs}
        return {iv: futures[iv].result() for iv in unique_ivs}
