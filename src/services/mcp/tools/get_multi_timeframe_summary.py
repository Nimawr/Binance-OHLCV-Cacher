"""MCP tool: get_multi_timeframe_summary."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.cache import read_cached_ohlcv
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol
from services.indicators import compute_custom_indicators, compute_indicators, parse_indicator_spec
from ._common import load_state, read_cached_pair, resolve_market

DEFAULT_SUMMARY_INTERVALS = ("15m", "1h", "4h", "1d")

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get_summary",
    "description": (
        "Summarize latest price, period change %, and technical indicators (RSI, EMA, SMA, MACD, ATR) "
        "from local cache across multiple timeframes in a single call. Supports filtering or customizing "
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
                "description": "List of timeframes to summarize (defaults to saved intervals or 15m, 1h, 4h, 1d).",
            },
            "market": {
                "type": "string",
                "enum": ["futures", "spot"],
                "description": "Binance market type. Defaults to saved state market.",
            },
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


def _summarize_candles(
    data: Optional[Dict[str, Any]],
    missing_msg: str,
    indicators_spec: Any = None,
) -> Dict[str, Any]:
    if data is None:
        return {"status": "unavailable", "error": missing_msg}
    candles = data.get("candles", [])
    indicators = (
        compute_indicators(candles)
        if indicators_spec is None
        else compute_custom_indicators(candles, spec=indicators_spec, history=1)
    )
    latest = candles[-1] if candles else None
    first = candles[0] if candles else None
    change_pct = None
    if first and latest and float(first["open"]) > 0:
        change_pct = round(
            (float(latest["close"]) - float(first["open"])) / float(first["open"]) * 100.0,
            4,
        )
    latest_time = (latest.get("datetime_utc") or latest.get("open_time_utc")) if latest else None
    return {
        "status": "ok",
        "candle_count": len(candles),
        "latest_close": float(latest["close"]) if latest else None,
        "latest_time_utc": latest_time,
        "window_change_pct": change_pct,
        "indicators": indicators,
    }


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the get_multi_timeframe_summary MCP tool from local cache."""
    del timeout, proxy
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("'symbol' is required.")

    indicators_spec = args.get("indicators")
    if indicators_spec is not None:
        parse_indicator_spec(indicators_spec)

    state = load_state(cache_dir)
    market = resolve_market(args, state)
    norm_sym = normalize_symbol(symbol)
    btcpair = bool(args.get("btcpair", False))
    raw_intervals = args.get("intervals") or state.get("intervals") or list(DEFAULT_SUMMARY_INTERVALS)
    intervals: List[str] = [normalize_interval(str(iv)) for iv in raw_intervals]

    timeframes: Dict[str, Any] = {}
    for iv in intervals:
        if not btcpair:
            usdt_res = read_cached_ohlcv(
                symbol=norm_sym,
                interval=iv,
                market=market,
                cache_dir=cache_dir,
                limit=300,
            )
            timeframes[iv] = _summarize_candles(
                usdt_res,
                f"No cached candles for {norm_sym} {iv} ({market}).",
                indicators_spec=indicators_spec,
            )
            continue

        pair = read_cached_pair(
            symbol=norm_sym,
            interval=iv,
            market=market,
            limit=300,
            cache_dir=cache_dir,
        )
        if norm_sym == "BTCUSDT":
            btc_summary: Dict[str, Any] = {
                "status": "not_applicable",
                "error": "Ratio vs BTCUSDT is not applicable for BTCUSDT itself.",
            }
        else:
            btc_summary = _summarize_candles(
                pair["coin_btc"],
                f"No cached ratio candles for {norm_sym}/BTCUSDT {iv} ({market}).",
                indicators_spec=indicators_spec,
            )
        timeframes[iv] = {
            "coin_usdt": _summarize_candles(
                pair["coin_usdt"],
                f"No cached candles for {norm_sym} {iv} ({market}).",
                indicators_spec=indicators_spec,
            ),
            "coin_btc": btc_summary,
        }

    return {
        "symbol": norm_sym,
        "market": market,
        "btcpair": btcpair,
        "intervals": intervals,
        "timeframes": timeframes,
    }
