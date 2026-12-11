"""MCP tool: get_ohlcv."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from core.cache.storage import _result_with_candles
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol, parse_time_to_ms
from core.formatters import compact_ohlcv_payload
from ._common import (
    CLOSED_ONLY_PROPERTY, candle_quality, candle_window, load_state, read_analysis_series, read_cached_pair, resolve_closed_only, resolve_market,
)

DEFAULT_LIMIT = 100

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get",
    "description": (
        "Fetch cached OHLCV candlestick data for a Binance symbol across one or more timeframes, "
        "each with its own candle limit, in compact [t, o, h, l, c, v] array format. "
        "Optionally filter cached candles by opening time with 'start_time' and 'end_time'. "
        "Optionally include synthetic coin/BTC ratio candles via 'btcpair'."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Trading pair or base asset (e.g. SOLUSDT or SOL).",
            },
            "timeframes": {
                "type": "array",
                "description": (
                    "List of timeframes with per-timeframe candle limits "
                    "(e.g. [{'interval': '1h', 'limit': 100}, {'interval': '4h', 'limit': 50}]). "
                    "Defaults to [{'interval': '1h', 'limit': 100}]."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "interval": {
                            "type": "string",
                            "description": "Candlestick timeframe (e.g. 1m, 5m, 15m, 1h, 4h, 1d).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Number of most recent matching candles to return (1-1000).",
                            "default": DEFAULT_LIMIT,
                            "minimum": 1,
                            "maximum": 1000,
                        },
                    },
                    "required": ["interval"],
                },
                "minItems": 1,
            },
            "market": {
                "type": "string",
                "enum": ["futures", "spot"],
                "description": "Binance market type. Defaults to saved state market.",
            },
            "start_time": {
                "type": ["string", "integer"],
                "description": "Inclusive earliest candle opening time. Use an ISO-8601 date or datetime, or Unix seconds or milliseconds. Dates start at midnight UTC.",
            },
            "end_time": {
                "type": ["string", "integer"],
                "description": "Inclusive latest candle opening time. Use an ISO-8601 date or datetime, or Unix seconds or milliseconds. A date includes the entire UTC day.",
            },
            "closed_only": CLOSED_ONLY_PROPERTY,
            "btcpair": {
                "type": "boolean",
                "description": (
                    "If true, return both coin/USDT and coin/BTC (ratio vs BTCUSDT) candle lists "
                    "for each requested timeframe."
                ),
                "default": False,
            },
        },
        "required": ["symbol"],
    },
}


def _parse_timeframes(raw: Any) -> List[Tuple[str, int]]:
    if not raw:
        return [("1h", DEFAULT_LIMIT)]
    if not isinstance(raw, list):
        raise ValueError("'timeframes' must be a list of {'interval': ..., 'limit': ...} objects.")
    parsed: List[Tuple[str, int]] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("interval"):
            raise ValueError("Each item in 'timeframes' must be an object with 'interval'.")
        iv = normalize_interval(str(item["interval"]).strip())
        lim = max(1, min(1000, int(item.get("limit", DEFAULT_LIMIT))))
        parsed.append((iv, lim))
    return parsed


def _parse_time_bound(args: Dict[str, Any], key: str) -> Optional[int]:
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


def _format_entry(
    data: Optional[Dict[str, Any]],
    interval: str,
    limit: int,
    missing_error: str,
    closed_only: bool,
    time_range: Tuple[Optional[int], Optional[int]],
) -> Dict[str, Any]:
    if data is None:
        return {
            "status": "cache_miss", "limit": limit, "matched_count": 0, "truncated": False, "error": missing_error,
        }

    start_ms, end_ms = time_range
    bounded = start_ms is not None or end_ms is not None
    if bounded:
        in_range = []
        for candle in data["candles"]:
            ts = int(candle.get("timestamp", candle.get("open_time")))
            if (start_ms is None or ts >= start_ms) and (end_ms is None or ts <= end_ms):
                in_range.append(candle)
        data = {**data, "candles": in_range}

    candles = candle_window(data, len(data["candles"]), closed_only)
    matched_count = len(candles)
    truncated = matched_count > limit
    if truncated:
        candles = candles[-limit:]
    selection = {"limit": limit, "matched_count": matched_count, "truncated": truncated}
    quality = candle_quality(data, candles, interval)
    empty_range = bounded and not data["candles"]
    if closed_only and not candles and not empty_range:
        return {"status": "no_closed_candles", **selection, "data_quality": quality}
    if bounded or closed_only or truncated:
        data = _result_with_candles(data, candles)
    return {
        "status": "empty_range" if empty_range else "ok",
        **selection,
        "data": compact_ohlcv_payload(data),
        "data_quality": quality,
    }


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the get_ohlcv MCP tool from local cache."""
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("'symbol' is required.")

    start_ms = _parse_time_bound(args, "start_time")
    end_ms = _parse_time_bound(args, "end_time")
    if start_ms is not None and end_ms is not None and start_ms > end_ms:
        raise ValueError("'start_time' must be at or before 'end_time'.")
    time_range = (start_ms, end_ms)

    state = load_state(cache_dir)
    market = resolve_market(args, state)
    norm_sym = normalize_symbol(symbol)
    btcpair = bool(args.get("btcpair", False))
    closed_only = resolve_closed_only(args)
    tf_requests = _parse_timeframes(args.get("timeframes"))
    timeframes_out: Dict[str, Any] = {}
    for iv, lim in tf_requests:
        if not btcpair:
            usdt_res = read_analysis_series(
                symbol=norm_sym,
                interval=iv,
                market=market,
                cache_dir=cache_dir,
                timeout=timeout,
                proxy=proxy,
            )
            timeframes_out[iv] = _format_entry(
                usdt_res,
                iv,
                lim,
                f"No cached candles for {norm_sym} {iv} ({market}).",
                closed_only,
                time_range,
            )
            continue

        pair = read_cached_pair(
            symbol=norm_sym,
            interval=iv,
            market=market,
            limit=None,
            cache_dir=cache_dir,
            timeout=timeout,
            proxy=proxy,
        )
        usdt_entry = _format_entry(
            pair["coin_usdt"],
            iv,
            lim,
            f"No cached candles for {norm_sym} {iv} ({market}).",
            closed_only,
            time_range,
        )
        if norm_sym == "BTCUSDT":
            btc_entry: Dict[str, Any] = {
                "status": "not_applicable",
                "matched_count": 0,
                "truncated": False,
                "error": "Ratio vs BTCUSDT is not applicable for BTCUSDT itself.",
            }
        else:
            btc_entry = _format_entry(
                pair["coin_btc"],
                iv,
                lim,
                f"No cached ratio candles for {norm_sym}/BTCUSDT {iv} ({market}).",
                closed_only,
                time_range,
            )

        timeframes_out[iv] = {
            "coin_usdt": usdt_entry,
            "coin_btc": btc_entry,
        }

    return {
        "symbol": norm_sym,
        "market": market,
        "btcpair": btcpair,
        "closed_only": closed_only,
        "timeframes": timeframes_out,
    }
