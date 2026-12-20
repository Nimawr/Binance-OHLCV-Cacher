"""MCP tool: get_ohlcv."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from core.cache.storage import _result_with_candles
from core.config import DEFAULT_CACHE_DIR, ms_to_iso, normalize_interval, normalize_symbol
from core.exchanges import supports_ratio
from core.formatters import compact_ohlcv_payload
from ._common import (
    AS_OF_PROPERTY,
    CLOSED_ONLY_PROPERTY,
    END_TIME_PROPERTY,
    EXCHANGE_PROPERTY,
    MARKET_PROPERTY,
    START_TIME_PROPERTY,
    candle_quality,
    candle_window,
    filter_candles_by_time,
    load_state,
    parse_as_of,
    parse_time_range,
    read_analysis_intervals,
    resolve_closed_only,
    resolve_exchange_market,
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
            "exchange": EXCHANGE_PROPERTY,
            "market": MARKET_PROPERTY,
            "start_time": START_TIME_PROPERTY,
            "end_time": END_TIME_PROPERTY,
            "as_of": AS_OF_PROPERTY,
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
        in_range = filter_candles_by_time(data["candles"], start_ms, end_ms)
        data = {**data, "candles": in_range}

    candles = candle_window(data, len(data["candles"]), closed_only, from_start=False)
    matched_count = len(candles)
    # In range mode (start_time and/or end_time), return the full range and ignore limit.
    truncated = (not bounded) and matched_count > limit
    if truncated:
        candles = candles[-limit:]
    selection = {"limit": None if bounded else limit, "matched_count": matched_count, "truncated": truncated}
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

    start_ms, end_ms = parse_time_range(args)
    as_of_ms = parse_as_of(args)
    time_range = (start_ms, end_ms)
    start_arg = str(start_ms) if start_ms is not None else None
    end_arg = str(end_ms) if end_ms is not None else None

    state = load_state(cache_dir)
    exchange, market = resolve_exchange_market(args, state, symbol=symbol)
    norm_sym = normalize_symbol(symbol)
    ratio_supported = supports_ratio(market)
    btcpair = bool(args.get("btcpair", False))
    closed_only = resolve_closed_only(args)
    tf_requests = _parse_timeframes(args.get("timeframes"))
    fetched_by_iv = read_analysis_intervals(
        symbol=norm_sym,
        intervals=[iv for iv, _ in tf_requests],
        market=market,
        cache_dir=cache_dir,
        btcpair=btcpair and ratio_supported,
        timeout=None if as_of_ms is not None else timeout,
        proxy=proxy,
        start_time=start_arg,
        end_time=end_arg,
        as_of_ms=as_of_ms,
    )
    timeframes_out: Dict[str, Any] = {}
    for iv, lim in tf_requests:
        pair = fetched_by_iv[iv]
        if not btcpair:
            timeframes_out[iv] = _format_entry(
                pair["coin_usdt"],
                iv,
                lim,
                f"No cached candles for {norm_sym} {iv} ({market}).",
                closed_only,
                time_range,
            )
            continue

        usdt_entry = _format_entry(
            pair["coin_usdt"],
            iv,
            lim,
            f"No cached candles for {norm_sym} {iv} ({market}).",
            closed_only,
            time_range,
        )
        if not ratio_supported:
            btc_entry: Dict[str, Any] = {
                "status": "not_applicable",
                "matched_count": 0,
                "truncated": False,
                "error": f"Ratio vs BTCUSDT is not applicable for {exchange} ({market}).",
            }
        elif norm_sym == "BTCUSDT":
            btc_entry = {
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

    result = {
        "symbol": norm_sym,
        "exchange": exchange,
        "market": market,
        "btcpair": btcpair,
        "closed_only": closed_only,
        "timeframes": timeframes_out,
    }
    if as_of_ms is not None:
        result["as_of"] = ms_to_iso(as_of_ms)
    return result
