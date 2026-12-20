"""MCP tool: get_indicators."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.config import DEFAULT_CACHE_DIR, ms_to_iso, normalize_interval, normalize_symbol
from core.exchanges import supports_ratio
from services.indicators import compute_custom_indicators, parse_indicator_spec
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
    read_analysis_series,
    read_cached_pair,
    resolve_closed_only,
    resolve_exchange_market,
)

DEFAULT_HISTORY = 1
MAX_HISTORY = 200

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_indicators",
    "description": (
        "Compute technical indicators (EMA, SMA, MACD, RSI, ATR) from local cached candles "
        "with custom periods and optional historical tail values ('history') for trend/crossover analysis."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Trading pair or base asset (e.g. BTCUSDT or BTC).",
            },
            "interval": {
                "type": "string",
                "description": "Candlestick timeframe (e.g. 15m, 1h, 4h, 1d). Defaults to first saved interval or '1h'.",
            },
            "exchange": EXCHANGE_PROPERTY,
            "market": MARKET_PROPERTY,
            "start_time": START_TIME_PROPERTY,
            "end_time": END_TIME_PROPERTY,
            "as_of": AS_OF_PROPERTY,
            "closed_only": CLOSED_ONLY_PROPERTY,
            "btcpair": {
                "type": "boolean",
                "description": "If true, compute indicators for both coin/USDT and coin/BTC.",
                "default": False,
            },
            "indicators": {
                "description": (
                    "Custom indicator specification. Either a list of names "
                    "(e.g. ['ema9', 'ema21', 'sma200', 'macd']) or an object with custom periods "
                    "(e.g. {'ema': [9, 21, 55], 'sma': [50, 200], 'macd': {'fast': 12, 'slow': 26, 'signal': 9}})."
                ),
            },
            "history": {
                "type": "integer",
                "description": (
                    "Number of most recent indicator values to return (1-200). "
                    "1 returns latest scalar values; >1 returns aligned lists with 'timestamps'."
                ),
                "default": DEFAULT_HISTORY,
                "minimum": 1,
                "maximum": MAX_HISTORY,
            },
        },
        "required": ["symbol"],
    },
}


def _compute_entry(
    data: Optional[Dict[str, Any]],
    spec: Any,
    history: int,
    missing_msg: str,
    *,
    interval: str,
    limit: int,
    closed_only: bool,
    from_start: bool = False,
) -> Dict[str, Any]:
    if data is None:
        return {"status": "cache_miss", "error": missing_msg}
    candles = candle_window(data, limit, closed_only, from_start=from_start)
    quality = candle_quality(data, candles, interval)
    if closed_only and not candles:
        return {"status": "no_closed_candles", "candle_count": 0, "data_quality": quality}
    indicator_count = quality["contiguous_tail_count"]
    indicator_candles = candles[-indicator_count:] if indicator_count else []
    latest = candles[-1] if candles else None
    latest_time = (latest.get("datetime_utc") or latest.get("open_time_utc")) if latest else None
    return {
        "status": "ok",
        "candle_count": len(candles),
        "indicator_candle_count": indicator_count,
        "latest_close": float(latest["close"]) if latest else None,
        "latest_time_utc": latest_time,
        "indicators": compute_custom_indicators(indicator_candles, spec=spec, history=history),
        "data_quality": quality,
    }


def _required_candle_limit(parsed_spec: Dict[str, Any], history: int) -> int:
    max_period = 0
    for key in ("ema", "sma", "rsi", "atr"):
        if parsed_spec[key]:
            max_period = max(max_period, max(parsed_spec[key]))
    for mcfg in parsed_spec["macd"]:
        max_period = max(max_period, mcfg["slow"] + mcfg["signal"])
    return min(1000, max(300, max_period + history + 50))


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: Optional[int] = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the get_indicators MCP tool from local cache."""
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("'symbol' is required.")

    raw_history = args.get("history", DEFAULT_HISTORY)
    if isinstance(raw_history, bool) or not isinstance(raw_history, int):
        raise ValueError("'history' must be an integer between 1 and 200.")
    history = max(1, min(MAX_HISTORY, raw_history))

    indicators_spec = args.get("indicators")
    parsed_spec = parse_indicator_spec(indicators_spec)
    read_limit = _required_candle_limit(parsed_spec, history)

    start_ms, end_ms = parse_time_range(args)
    as_of_ms = parse_as_of(args)
    bounded = start_ms is not None or end_ms is not None
    start_arg = str(start_ms) if start_ms is not None else None
    end_arg = str(end_ms) if end_ms is not None else None
    from_start = start_ms is not None
    eff_timeout = None if as_of_ms is not None else timeout

    state = load_state(cache_dir)
    exchange, market = resolve_exchange_market(args, state, symbol=symbol)
    norm_sym = normalize_symbol(symbol)
    ratio_supported = supports_ratio(market)
    btcpair = bool(args.get("btcpair", False))
    closed_only = resolve_closed_only(args)
    default_iv = state["intervals"][0] if state.get("intervals") else "1h"
    interval = normalize_interval(str(args.get("interval") or default_iv).strip())

    if not btcpair:
        usdt_res = read_analysis_series(
            symbol=norm_sym,
            interval=interval,
            market=market,
            cache_dir=cache_dir,
            timeout=eff_timeout,
            proxy=proxy,
            limit=None if (closed_only or bounded) else read_limit,
            start_time=start_arg,
            end_time=end_arg,
            as_of_ms=as_of_ms,
        )
        entry = _compute_entry(
            usdt_res,
            indicators_spec,
            history,
            f"No cached candles for {norm_sym} {interval} ({market}).",
            interval=interval,
            limit=read_limit,
            closed_only=closed_only,
            from_start=from_start,
        )
        result = {
            "symbol": norm_sym,
            "interval": interval,
            "exchange": exchange,
            "market": market,
            "btcpair": False,
            "closed_only": closed_only,
            "history": history,
            **entry,
        }
        if as_of_ms is not None:
            result["as_of"] = ms_to_iso(as_of_ms)
        return result

    pair = read_cached_pair(
        symbol=norm_sym,
        interval=interval,
        market=market,
        limit=None if (closed_only or bounded) else read_limit,
        cache_dir=cache_dir,
        timeout=eff_timeout,
        proxy=proxy,
        start_time=start_arg,
        end_time=end_arg,
        as_of_ms=as_of_ms,
    )
    usdt_entry = _compute_entry(
        pair["coin_usdt"],
        indicators_spec,
        history,
        f"No cached candles for {norm_sym} {interval} ({market}).",
        interval=interval,
        limit=read_limit,
        closed_only=closed_only,
        from_start=from_start,
    )
    if not ratio_supported:
        btc_entry: Dict[str, Any] = {
            "status": "not_applicable",
            "error": f"Ratio vs BTCUSDT is not applicable for {exchange} ({market}).",
        }
    elif norm_sym == "BTCUSDT":
        btc_entry = {
            "status": "not_applicable",
            "error": "Ratio vs BTCUSDT is not applicable for BTCUSDT itself.",
        }
    else:
        btc_entry = _compute_entry(
            pair["coin_btc"],
            indicators_spec,
            history,
            f"No cached ratio candles for {norm_sym}/BTCUSDT {interval} ({market}).",
            interval=interval,
            limit=read_limit,
            closed_only=closed_only,
            from_start=from_start,
        )
    result = {
        "symbol": norm_sym,
        "interval": interval,
        "exchange": exchange,
        "market": market,
        "btcpair": True,
        "closed_only": closed_only,
        "history": history,
        "coin_usdt": usdt_entry,
        "coin_btc": btc_entry,
    }
    if as_of_ms is not None:
        result["as_of"] = ms_to_iso(as_of_ms)
    return result
