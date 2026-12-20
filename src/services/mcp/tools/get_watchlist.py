"""MCP tool: get_watchlist."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.cache import read_cached_meta
from core.config import DEFAULT_CACHE_DIR, normalize_symbol
from core.exchanges import supports_ratio
from ._common import EXCHANGE_PROPERTY, MARKET_PROPERTY, load_state, resolve_exchange_market

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get_watchlist",
    "description": (
        "List saved watchlist symbols, configured timeframes, and cached intervals across exchanges "
        "(Binance futures/spot and CRYPTOCAP macro). Pass 'symbol' to return only that watchlist entry "
        "with candle counts and cache update times."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Filter to a saved trading pair, base asset, or macro index (e.g. BNBUSDT, BNB, BTC.D).",
            },
            "exchange": EXCHANGE_PROPERTY,
            "market": MARKET_PROPERTY,
        },
    },
}


def _collect_watchlist_items(
    symbols: List[str],
    intervals: List[str],
    market: str,
    cache_dir: str,
    *,
    include_details: bool = False,
) -> List[Dict[str, Any]]:
    ratio_supported = supports_ratio(market)
    btc_cached_by_iv: Dict[str, bool] = {}
    if ratio_supported:
        for iv in intervals:
            btc_meta = read_cached_meta("BTCUSDT", iv, market=market, cache_dir=cache_dir)
            btc_cached_by_iv[iv] = bool(btc_meta and int(btc_meta.get("count") or 0) > 0)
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
                if include_details:
                    cache_details[iv] = {"candle_count": count, "fetched_at_utc": fetched_at}
                if ratio_supported and sym != "BTCUSDT" and btc_cached_by_iv.get(iv):
                    cached_btc_pair_intervals.append(iv)

        item: Dict[str, Any] = {
            "symbol": sym,
            "cached_intervals": cached_intervals,
            "btcpair_cached": bool(cached_btc_pair_intervals),
            "cached_btc_pair_intervals": cached_btc_pair_intervals,
            "latest_close": latest_close,
            "latest_time_utc": latest_time,
        }
        if include_details:
            item["cache_details"] = cache_details
        items.append(item)
    return items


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
    symbol_filter = normalize_symbol(args["symbol"]) if "symbol" in args and args["symbol"] else None
    exchange, market = resolve_exchange_market(args, state, symbol=symbol_filter)
    intervals: List[str] = list(state.get("intervals", []))

    if market == "macro":
        symbols: List[str] = list(state.get("macro_symbols", []))
    else:
        symbols = list(state.get("symbols", []))

    if symbol_filter is not None:
        symbols = [symbol_filter] if symbol_filter in symbols else []

    items = _collect_watchlist_items(
        symbols, intervals, market, cache_dir, include_details=(symbol_filter is not None),
    )
    payload: Dict[str, Any] = {
        "exchange": exchange,
        "market": market,
        "intervals": intervals,
        "count": len(items),
        "symbols": items,
    }
    # When querying Binance watchlist without an explicit symbol filter, also expose macro indices.
    if symbol_filter is None and market != "macro" and not args.get("exchange"):
        macro_syms = list(state.get("macro_symbols", []))
        if macro_syms:
            payload["macro_symbols"] = _collect_watchlist_items(
                macro_syms, intervals, "macro", cache_dir, include_details=False,
            )
    return payload
