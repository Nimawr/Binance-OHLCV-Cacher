"""MCP tool: get_multi_timeframe_summary."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.config import DEFAULT_CACHE_DIR, VALID_INTERVALS, _interval_to_ms, ms_to_iso, normalize_interval, normalize_symbol
from core.exchanges import supports_ratio
from services.indicators import compute_custom_indicators, compute_indicators, parse_indicator_spec
from ._common import (
    AS_OF_PROPERTY,
    CLOSED_ONLY_PROPERTY,
    END_TIME_PROPERTY,
    EXCHANGE_PROPERTY,
    MARKET_PROPERTY,
    START_TIME_PROPERTY,
    candle_quality,
    candle_window,
    load_state,
    parse_as_of,
    parse_time_range,
    read_analysis_intervals,
    resolve_closed_only,
    resolve_exchange_market,
)

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get_summary",
    "description": (
        "Summarize latest price, period change %, and technical indicators (RSI, EMA, SMA, MACD, ATR) "
        "from the available cached history across multiple timeframes in a single call. Supports filtering or customizing "
        "indicator periods via 'indicators', and optional coin/BTC via 'btcpair'."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Trading pair or base asset (e.g. BTCUSDT or BTC).",
            },
            "intervals": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Timeframes to summarize. Omit or pass an empty array to use only timeframes with cached "
                    "candles for this symbol and market. Explicitly requested timeframes without data are unavailable."
                ),
            },
            "exchange": EXCHANGE_PROPERTY,
            "market": MARKET_PROPERTY,
            "start_time": START_TIME_PROPERTY,
            "end_time": END_TIME_PROPERTY,
            "as_of": AS_OF_PROPERTY,
            "closed_only": CLOSED_ONLY_PROPERTY,
            "btcpair": {
                "type": "boolean",
                "description": "If true, include summary for both coin/USDT and coin/BTC per timeframe.",
                "default": False,
            },
            "indicators": {
                "description": (
                    "Optional indicator filter or custom configuration. Either a list of names "
                    "(e.g. ['ema9', 'ema21', 'sma200', 'rsi14', 'macd']) or an object with custom periods "
                    "(e.g. {'ema': [9, 21, 55], 'sma': [50, 200], 'macd': {'fast': 12, 'slow': 26, 'signal': 9}})."
                ),
            },
        },
        "required": ["symbol"],
    },
}


def _required_summary_limit(parsed_spec: Optional[Dict[str, Any]]) -> int:
    """Compute trailing candle window needed for summary indicators (300..1000)."""
    if parsed_spec is None:
        return 300
    max_period = 0
    for key in ("ema", "sma", "rsi", "atr"):
        if parsed_spec[key]:
            max_period = max(max_period, max(parsed_spec[key]))
    for mcfg in parsed_spec["macd"]:
        max_period = max(max_period, mcfg["slow"] + mcfg["signal"])
    return min(1000, max(300, max_period + 50))


def _summarize_candles(
    data: Optional[Dict[str, Any]],
    missing_msg: str,
    interval: str,
    closed_only: bool,
    indicators_spec: Any = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    if not data or not data["candles"]:
        return {"status": "cache_miss", "error": missing_msg}
    window_limit = limit if (limit is not None and limit > 0) else len(data["candles"])
    candles = candle_window(data, window_limit, closed_only)
    quality = candle_quality(data, candles, interval)
    if closed_only and not candles:
        return {"status": "no_closed_candles", "candle_count": 0, "data_quality": quality}
    indicator_count = quality["contiguous_tail_count"]
    indicator_candles = candles[-indicator_count:]
    indicators = (
        compute_indicators(indicator_candles)
        if indicators_spec is None
        else compute_custom_indicators(indicator_candles, spec=indicators_spec, history=1)
    )
    latest = candles[-1] if candles else None
    first = candles[0] if candles else None
    change_pct = None
    if quality["status"] == "continuous" and first and latest and float(first["open"]) > 0:
        change_pct = round(
            (float(latest["close"]) - float(first["open"])) / float(first["open"]) * 100.0,
            4,
        )
    latest_time = (latest.get("datetime_utc") or latest.get("open_time_utc")) if latest else None
    return {
        "status": "ok",
        "candle_count": len(candles),
        "indicator_candle_count": indicator_count,
        "latest_close": float(latest["close"]) if latest else None,
        "latest_time_utc": latest_time,
        "window_change_pct": change_pct,
        "indicators": indicators,
        "data_quality": quality,
    }


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: Optional[int] = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the get_multi_timeframe_summary MCP tool from local cache."""
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("'symbol' is required.")

    indicators_spec = args.get("indicators")
    parsed_spec = parse_indicator_spec(indicators_spec) if indicators_spec is not None else None
    summary_limit = _required_summary_limit(parsed_spec)

    start_ms, end_ms = parse_time_range(args)
    as_of_ms = parse_as_of(args)
    range_mode = start_ms is not None or end_ms is not None
    start_arg = str(start_ms) if start_ms is not None else None
    end_arg = str(end_ms) if end_ms is not None else None

    state = load_state(cache_dir)
    exchange, market = resolve_exchange_market(args, state, symbol=symbol)
    norm_sym = normalize_symbol(symbol)
    ratio_supported = supports_ratio(market)
    btcpair = bool(args.get("btcpair", False))
    closed_only = resolve_closed_only(args)
    raw_intervals = args.get("intervals")
    if raw_intervals is not None and not isinstance(raw_intervals, list):
        raise ValueError("'intervals' must be an array of timeframes.")
    automatic = not raw_intervals
    if automatic:
        # Keep the watchlist order for configured timeframes, then check the
        # other supported intervals in case they were cached separately.
        from core.cache import read_cached_meta

        candidates = list(dict.fromkeys([
            *state.get("intervals", []),
            *sorted(VALID_INTERVALS, key=_interval_to_ms, reverse=True),
        ]))
        intervals = [
            iv for iv in candidates
            if (meta := read_cached_meta(norm_sym, iv, market=market, cache_dir=cache_dir))
            and int(meta.get("count") or 0) > 0
        ]
    else:
        intervals = [normalize_interval(str(iv)) for iv in raw_intervals]

    read_limit = None if (range_mode or closed_only) else summary_limit
    window_limit = None if range_mode else summary_limit
    fetched_by_iv = read_analysis_intervals(
        symbol=norm_sym,
        intervals=intervals,
        market=market,
        cache_dir=cache_dir,
        btcpair=btcpair and ratio_supported,
        limits={iv: read_limit for iv in intervals} if read_limit is not None else None,
        timeout=None if as_of_ms is not None else timeout,
        proxy=proxy,
        start_time=start_arg,
        end_time=end_arg,
        as_of_ms=as_of_ms,
    )
    timeframes: Dict[str, Any] = {}
    for iv in intervals:
        pair = fetched_by_iv[iv]
        if not btcpair:
            usdt_res = pair["coin_usdt"]
            if automatic and (not usdt_res or not usdt_res["candles"]):
                continue
            timeframes[iv] = _summarize_candles(
                usdt_res,
                f"No cached candles for {norm_sym} {iv} ({market}).",
                interval=iv,
                closed_only=closed_only,
                indicators_spec=indicators_spec,
                limit=window_limit,
            )
            continue

        if automatic and not any(data and data["candles"] for data in pair.values()):
            continue
        if not ratio_supported:
            btc_summary: Dict[str, Any] = {
                "status": "not_applicable",
                "error": f"Ratio vs BTCUSDT is not applicable for {exchange} ({market}).",
            }
        elif norm_sym == "BTCUSDT":
            btc_summary = {
                "status": "not_applicable",
                "error": "Ratio vs BTCUSDT is not applicable for BTCUSDT itself.",
            }
        else:
            btc_summary = _summarize_candles(
                pair["coin_btc"],
                f"No cached ratio candles for {norm_sym}/BTCUSDT {iv} ({market}).",
                interval=iv,
                closed_only=closed_only,
                indicators_spec=indicators_spec,
                limit=window_limit,
            )
        entries = {
            "coin_usdt": _summarize_candles(
                pair["coin_usdt"],
                f"No cached candles for {norm_sym} {iv} ({market}).",
                interval=iv,
                closed_only=closed_only,
                indicators_spec=indicators_spec,
                limit=window_limit,
            ),
            "coin_btc": btc_summary,
        }
        timeframes[iv] = (
            {key: entry for key, entry in entries.items() if entry["status"] != "cache_miss"}
            if automatic else entries
        )

    result = {
        "symbol": norm_sym,
        "exchange": exchange,
        "market": market,
        "btcpair": btcpair,
        "closed_only": closed_only,
        "intervals": list(timeframes) if automatic else intervals,
        "timeframes": timeframes,
    }
    if as_of_ms is not None:
        result["as_of"] = ms_to_iso(as_of_ms)
    return result
