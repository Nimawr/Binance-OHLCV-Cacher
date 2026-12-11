"""Shared helpers for MCP tool implementations."""

from __future__ import annotations

from itertools import islice
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from core.cache import (
    _load_interactive_state,
    detect_candle_gaps,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
    sync_ratio_to_cache,
)
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol

VALID_MARKETS = ("futures", "spot")
CLOSED_ONLY_PROPERTY = {
    "type": "boolean",
    "description": "Use only closed candles. Apply candle limits after filtering.",
    "default": False,
}


def resolve_closed_only(args: Dict[str, Any]) -> bool:
    closed_only = args.get("closed_only", False)
    if not isinstance(closed_only, bool):
        raise ValueError("'closed_only' must be a boolean.")
    return closed_only


def candle_window(data: Dict[str, Any], limit: int, closed_only: bool) -> List[Dict[str, Any]]:
    candles = data["candles"]
    if closed_only:
        # The cache reader supplies the full history in this mode so an open candle
        # cannot take the place of an older closed candle within the requested limit.
        selected = list(islice((c for c in reversed(candles) if c.get("is_closed") is True), limit))
        selected.reverse()
        return selected
    return candles if len(candles) <= limit else candles[-limit:]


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
        "contiguous_tail_count": tail_count,
        "latest_candle_closed": candles[-1].get("is_closed") if candles else None,
    }


def load_state(cache_dir: str = DEFAULT_CACHE_DIR) -> Dict[str, Any]:
    """Load persisted interactive state without requiring CLI args."""
    dummy_args = SimpleNamespace(market="futures", intervals=None)
    return _load_interactive_state(cache_dir, dummy_args, market_explicit=False)


def resolve_market(args: Dict[str, Any], state: Dict[str, Any]) -> str:
    """Resolve and validate market ('futures' or 'spot') from tool args or saved state."""
    raw = str(args.get("market") or state.get("market") or "futures").strip().lower()
    if raw not in VALID_MARKETS:
        raise ValueError(f"Unsupported market '{raw}'. Must be one of: {', '.join(VALID_MARKETS)}.")
    return raw


def read_cached_pair(
    *,
    symbol: str,
    interval: str,
    market: str,
    limit: Optional[int],
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Dict[str, Any]:
    """Read cached coin/USDT and coin/BTC candles without making network requests."""
    norm_sym = normalize_symbol(symbol)
    norm_iv = normalize_interval(interval)
    usdt_res: Optional[Dict[str, Any]] = read_cached_ohlcv(
        symbol=norm_sym,
        interval=norm_iv,
        market=market,
        cache_dir=cache_dir,
        limit=limit,
    )
    if norm_sym == "BTCUSDT":
        btc_res: Optional[Dict[str, Any]] = None
    else:
        btc_res = read_cached_ratio_ohlcv(
            numerator=norm_sym,
            denominator="BTCUSDT",
            interval=norm_iv,
            market=market,
            cache_dir=cache_dir,
            limit=limit,
        )
        if btc_res is None and usdt_res and usdt_res["candles"]:
            sync_ratio_to_cache(
                numerator=norm_sym,
                denominator="BTCUSDT",
                interval=norm_iv,
                market=market,
                cache_dir=cache_dir,
            )
            btc_res = read_cached_ratio_ohlcv(
                numerator=norm_sym,
                denominator="BTCUSDT",
                interval=norm_iv,
                market=market,
                cache_dir=cache_dir,
                limit=limit,
            )
    return {"coin_usdt": usdt_res, "coin_btc": btc_res}
