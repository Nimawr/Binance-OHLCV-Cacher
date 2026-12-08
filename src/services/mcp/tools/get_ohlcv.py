"""MCP tool: get_ohlcv."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from core.cache import read_cached_ohlcv
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol
from core.formatters import compact_ohlcv_payload
from ._common import load_state, read_cached_pair, resolve_market

DEFAULT_LIMIT = 100

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get",
    "description": (
        "Fetch cached OHLCV candlestick data for a Binance symbol across one or more timeframes, "
        "each with its own candle limit, in compact [t, o, h, l, c, v] array format. "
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
                            "description": "Number of most recent candles to return (1-1000).",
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
    limit: int,
    missing_error: str,
) -> Dict[str, Any]:
    if data is None:
        return {"status": "cache_miss", "limit": limit, "error": missing_error}
    return {"status": "ok", "limit": limit, "data": compact_ohlcv_payload(data)}


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the get_ohlcv MCP tool from local cache."""
    del timeout, proxy
    symbol = str(args.get("symbol") or "").strip()
    if not symbol:
        raise ValueError("'symbol' is required.")

    state = load_state(cache_dir)
    market = resolve_market(args, state)
    norm_sym = normalize_symbol(symbol)
    btcpair = bool(args.get("btcpair", False))
    tf_requests = _parse_timeframes(args.get("timeframes"))

    timeframes_out: Dict[str, Any] = {}
    for iv, lim in tf_requests:
        if not btcpair:
            usdt_res = read_cached_ohlcv(
                symbol=norm_sym,
                interval=iv,
                market=market,
                cache_dir=cache_dir,
                limit=lim,
            )
            timeframes_out[iv] = _format_entry(
                usdt_res,
                lim,
                f"No cached candles for {norm_sym} {iv} ({market}).",
            )
            continue

        pair = read_cached_pair(
            symbol=norm_sym,
            interval=iv,
            market=market,
            limit=lim,
            cache_dir=cache_dir,
        )
        usdt_entry = _format_entry(
            pair["coin_usdt"],
            lim,
            f"No cached candles for {norm_sym} {iv} ({market}).",
        )
        if norm_sym == "BTCUSDT":
            btc_entry: Dict[str, Any] = {
                "status": "not_applicable",
                "error": "Ratio vs BTCUSDT is not applicable for BTCUSDT itself.",
            }
        else:
            btc_entry = _format_entry(
                pair["coin_btc"],
                lim,
                f"No cached ratio candles for {norm_sym}/BTCUSDT {iv} ({market}).",
            )

        timeframes_out[iv] = {
            "coin_usdt": usdt_entry,
            "coin_btc": btc_entry,
        }

    return {
        "symbol": norm_sym,
        "market": market,
        "btcpair": btcpair,
        "timeframes": timeframes_out,
    }
