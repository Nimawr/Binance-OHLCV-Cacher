"""Registry of all MCP tools."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from core.config import DEFAULT_CACHE_DIR
from . import (
    get_chart,
    get_indicators,
    get_multi_timeframe_summary,
    get_ohlcv,
    get_watchlist,
    health,
    manage_watchlist,
)

ToolHandler = Callable[..., Dict[str, Any]]

_TOOL_MODULES = (
    health,
    get_ohlcv,
    get_indicators,
    get_chart,
    get_multi_timeframe_summary,
    get_watchlist,
    manage_watchlist,
)

TOOLS: List[Dict[str, Any]] = [mod.TOOL_SPEC for mod in _TOOL_MODULES]
TOOL_HANDLERS: Dict[str, ToolHandler] = {
    mod.TOOL_SPEC["name"]: mod.run for mod in _TOOL_MODULES
}


def get_tool_definitions() -> List[Dict[str, Any]]:
    """Return MCP tool definitions for tools/list."""
    return list(TOOLS)


def call_tool(
    name: str,
    arguments: Optional[Dict[str, Any]] = None,
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Dispatch a tool call by name and return its structured JSON result."""
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise KeyError(f"Unknown MCP tool: {name}")
    return handler(
        arguments or {},
        cache_dir=cache_dir,
        timeout=timeout,
        proxy=proxy,
    )


__all__ = [
    "TOOLS",
    "TOOL_HANDLERS",
    "call_tool",
    "get_tool_definitions",
]
