"""MCP tool: manage_watchlist."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.cache import _save_interactive_state
from core.config import DEFAULT_CACHE_DIR, normalize_symbol
from ._common import VALID_MARKETS, load_state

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
                "description": "Which market cache to delete when delete_cache=true (defaults to 'all').",
                "default": "all",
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
    del timeout, proxy
    action = str(args.get("action") or "").strip().lower()
    if action not in ("add", "remove"):
        raise ValueError("'action' must be 'add' or 'remove'.")

    raw_symbols = args.get("symbols")
    if not isinstance(raw_symbols, list) or not raw_symbols:
        raise ValueError("'symbols' must be a non-empty list of symbol names.")

    delete_cache = bool(args.get("delete_cache", False))
    market_scope = str(args.get("market") or "all").strip().lower()
    if market_scope not in (*VALID_MARKETS, "all"):
        raise ValueError("'market' must be 'futures', 'spot', or 'all'.")

    state = load_state(cache_dir)
    current: List[str] = list(state.get("symbols", []))
    changed: List[str] = []
    deleted_cache_paths: List[str] = []

    for raw in raw_symbols:
        sym = normalize_symbol(str(raw))
        if action == "add" and sym not in current:
            current.append(sym)
            changed.append(sym)
        elif action == "remove":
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
    return result
