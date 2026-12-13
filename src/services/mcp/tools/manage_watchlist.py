"""MCP tool: manage_watchlist."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.cache import _save_interactive_state
from core.cache.state import _state_write_lock
from core.config import DEFAULT_CACHE_DIR, normalize_symbol
from network import rest as _rest
from ._common import VALID_MARKETS, load_state

_VALID_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_manage_watchlist",
    "description": (
        "Add or remove symbols in the saved watchlist (state.json), "
        "and optionally delete cached OHLCV files when removing symbols."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["add", "remove"],
                "description": "Whether to add or remove the given symbols.",
            },
            "symbols": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Symbols to add or remove (e.g. ['SOLUSDT', 'ETH']).",
                "minItems": 1,
            },
            "delete_cache": {
                "type": "boolean",
                "description": "When action is 'remove', also delete cached OHLCV directories from disk.",
                "default": False,
            },
            "market": {
                "type": "string",
                "enum": ["futures", "spot", "all"],
                "description": (
                    "Which market cache to delete when delete_cache=true (defaults to 'all'), "
                    "or which market to validate against when action='add' and validate=true."
                ),
                "default": "all",
            },
            "validate": {
                "type": "boolean",
                "description": "When action is 'add', verify each new symbol exists on Binance before adding.",
                "default": False,
            },
        },
        "required": ["action", "symbols"],
    },
}


def _delete_symbol_cache(cache_dir: str, symbol: str, market_scope: str) -> List[str]:
    markets = VALID_MARKETS if market_scope == "all" else (market_scope,)
    deleted: List[str] = []
    for mkt in markets:
        target = Path(cache_dir) / mkt / symbol
        if target.is_dir():
            shutil.rmtree(target)
            deleted.append(str(target))
    return deleted


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute the manage_watchlist MCP tool."""
    action = str(args.get("action") or "").strip().lower()
    if action not in ("add", "remove"):
        raise ValueError("'action' must be 'add' or 'remove'.")

    raw_symbols = args.get("symbols")
    if not isinstance(raw_symbols, list) or not raw_symbols:
        raise ValueError("'symbols' must be a non-empty list of symbol names.")

    delete_cache = bool(args.get("delete_cache", False))
    validate = bool(args.get("validate", False))
    market_scope = str(args.get("market") or "all").strip().lower()
    if market_scope not in (*VALID_MARKETS, "all"):
        raise ValueError("'market' must be 'futures', 'spot', or 'all'.")

    normalized_symbols: List[str] = []
    for raw in raw_symbols:
        raw_str = str(raw).strip()
        if not raw_str:
            raise ValueError("Symbol entries cannot be empty.")
        sym = normalize_symbol(raw_str)
        if not _VALID_SYMBOL_RE.fullmatch(sym):
            raise ValueError(f"Invalid symbol: {raw!r}.")
        if sym not in normalized_symbols:
            normalized_symbols.append(sym)

    invalid_symbols: List[Dict[str, str]] = []
    valid_add_symbols: List[str] = normalized_symbols
    if action == "add" and validate:
        snapshot = load_state(cache_dir)
        existing_set = set(snapshot.get("symbols", []))
        check_market = market_scope if market_scope in VALID_MARKETS else str(snapshot.get("market", "futures"))
        valid_add_symbols = []
        for sym in normalized_symbols:
            if sym in existing_set:
                valid_add_symbols.append(sym)
                continue
            try:
                res = _rest.fetch_ohlcv(
                    symbol=sym,
                    interval="1h",
                    limit=1,
                    market=check_market,
                    timeout=timeout,
                    proxy=proxy,
                )
                if not res.get("candles"):
                    raise RuntimeError(f"No candles returned for {sym} ({check_market}).")
                valid_add_symbols.append(sym)
            except Exception as exc:
                invalid_symbols.append({"symbol": sym, "error": str(exc)})

    changed: List[str] = []
    deleted_cache_paths: List[str] = []
    with _state_write_lock(cache_dir):
        state = load_state(cache_dir)
        current: List[str] = list(state.get("symbols", []))

        if action == "add":
            for sym in valid_add_symbols:
                if sym not in current:
                    current.append(sym)
                    changed.append(sym)
        else:
            for sym in normalized_symbols:
                if sym in current:
                    current.remove(sym)
                    changed.append(sym)
                if delete_cache:
                    deleted_cache_paths.extend(_delete_symbol_cache(cache_dir, sym, market_scope))

        state["symbols"] = current
        _save_interactive_state(cache_dir, state)

    result: Dict[str, Any] = {
        "action": action,
        "changed": changed,
        "watchlist": current,
        "count": len(current),
    }
    if delete_cache:
        result["deleted_cache_paths"] = deleted_cache_paths
    if validate and action == "add":
        result["invalid_symbols"] = invalid_symbols
    return result
