"""MCP tool: get_watchlist."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.cache import read_cached_meta, read_cached_ratio_meta
from core.config import DEFAULT_CACHE_DIR, normalize_symbol
from ._common import load_state, resolve_market

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get_watchlist",
    "description": (
        "List saved watchlist symbols, configured timeframes, and cached USDT and BTC ratio intervals. "
        "Pass 'symbol' to return only that watchlist entry with candle counts and cache update times."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Filter to a saved trading pair or base asset (e.g. BNBUSDT or BNB).",
            },
            "market": {
                "type": "string",
                "enum": ["futures", "spot"],
                "description": "Binance market type. Defaults to saved state market.",
            },
        },
    },
}


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the get_watchlist MCP tool."""
    del timeout, proxy
    state = load_state(cache_dir)
    market = resolve_market(args, state)
    symbols: List[str] = list(state.get("symbols", []))
    intervals: List[str] = list(state.get("intervals", []))
    symbol_filter = normalize_symbol(args["symbol"]) if "symbol" in args else None
    if symbol_filter is not None:
        symbols = [symbol_filter] if symbol_filter in symbols else []

    items: List[Dict[str, Any]] = []
    for sym in symbols:
        cached_intervals: List[str] = []
        cached_btc_pair_intervals: List[str] = []
        cache_details: Dict[str, Any] = {}
        latest_close: Optional[float] = None
        latest_time: Optional[str] = None
        latest_order = ("", "")
        for iv in intervals:
            meta = read_cached_meta(sym, iv, market=market, cache_dir=cache_dir)
            count = int(meta.get("count") or 0) if meta else 0
            if meta and count > 0:
                cached_intervals.append(iv)
                candle_time = meta.get("end_utc")
                fetched_at = meta.get("fetched_at_utc")
                order = (candle_time or "", fetched_at or "")
                if latest_close is None or order > latest_order:
                    if meta.get("latest_close") is not None:
                        latest_close = float(meta["latest_close"])
                    latest_time = candle_time
                    latest_order = order
                if symbol_filter is not None:
                    cache_details[iv] = {"candle_count": count, "fetched_at_utc": fetched_at}
            if sym != "BTCUSDT":
                btc_meta = read_cached_ratio_meta(
                    numerator=sym,
                    denominator="BTCUSDT",
                    interval=iv,
                    market=market,
                    cache_dir=cache_dir,
                )
                if btc_meta and int(btc_meta.get("count") or 0) > 0:
                    cached_btc_pair_intervals.append(iv)

        item: Dict[str, Any] = {
            "symbol": sym,
            "cached_intervals": cached_intervals,
            "btcpair_cached": bool(cached_btc_pair_intervals),
            "cached_btc_pair_intervals": cached_btc_pair_intervals,
            "latest_close": latest_close,
            "latest_time_utc": latest_time,
        }
        if symbol_filter is not None:
            item["cache_details"] = cache_details
        items.append(item)

    return {
        "market": market,
        "intervals": intervals,
        "count": len(items),
        "symbols": items,
    }
