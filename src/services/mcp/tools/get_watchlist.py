"""MCP tool: get_watchlist."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.cache import read_cached_ohlcv, read_cached_ratio_ohlcv
from core.config import DEFAULT_CACHE_DIR
from ._common import load_state, resolve_market

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_get_watchlist",
    "description": (
        "List saved watchlist symbols, configured timeframes, cached USDT & vs_BTCUSDT intervals per symbol, "
        "and latest cached close prices."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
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

    items: List[Dict[str, Any]] = []
    for sym in symbols:
        cached_intervals: List[str] = []
        cached_btc_pair_intervals: List[str] = []
        latest_close: Optional[float] = None
        latest_time: Optional[str] = None
        for iv in intervals:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=cache_dir)
            if cached and cached.get("candles"):
                cached_intervals.append(iv)
                if latest_close is None:
                    last = cached["candles"][-1]
                    latest_close = float(last["close"])
                    latest_time = last.get("datetime_utc") or last.get("open_time_utc")
            if sym != "BTCUSDT":
                btc_cached = read_cached_ratio_ohlcv(
                    numerator=sym,
                    denominator="BTCUSDT",
                    interval=iv,
                    market=market,
                    cache_dir=cache_dir,
                )
                if btc_cached and btc_cached.get("candles"):
                    cached_btc_pair_intervals.append(iv)

        items.append(
            {
                "symbol": sym,
                "cached_intervals": cached_intervals,
                "btcpair_cached": bool(cached_btc_pair_intervals),
                "cached_btc_pair_intervals": cached_btc_pair_intervals,
                "latest_close": latest_close,
                "latest_time_utc": latest_time,
            }
        )

    return {
        "market": market,
        "intervals": intervals,
        "count": len(items),
        "symbols": items,
    }
