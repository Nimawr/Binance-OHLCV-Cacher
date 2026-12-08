"""Shared helpers for MCP tool implementations."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Optional

from core.cache import (
    _load_interactive_state,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
    sync_ratio_to_cache,
)
from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol

VALID_MARKETS = ("futures", "spot")


def load_state(cache_dir: str = DEFAULT_CACHE_DIR) -> Dict[str, Any]:
    """Load persisted interactive state without requiring CLI args."""
    dummy_args = SimpleNamespace(market=None, intervals=None, cache_limit=None)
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
    limit: int,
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
        if btc_res is None and usdt_res is not None:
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
