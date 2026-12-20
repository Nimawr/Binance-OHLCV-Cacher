"""MCP tool: health."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.config import APP_VERSION, DEFAULT_CACHE_DIR
from ._common import load_state

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_health",
    "description": (
        "Check the health and live status of the Binance OHLCV service, "
        "including daemon state, WebSocket connection, local API, MCP server, and active market."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {},
    },
}


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
    caller: str = "mcp",
) -> Dict[str, Any]:
    """Execute the health MCP tool."""
    del args, timeout, proxy
    from services.daemon import get_daemon_status, read_daemon_live_status

    state = load_state(cache_dir)
    daemon = get_daemon_status(cache_dir)
    live = read_daemon_live_status(cache_dir) if daemon.get("running") else None

    ws_info = (live or {}).get("ws") if live else {"running": False, "connected": False}
    api_running = bool((live or {}).get("api_running", False)) or caller == "api"
    mcp_running = bool((live or {}).get("mcp_running", False)) or caller == "mcp"
    sse_running = bool((live or {}).get("sse_running", False))
    shared_port = int((live or {}).get("api_port", state.get("api_port", 8080)))

    daemon_enabled = bool(state.get("daemon_mode", False))
    bg_running = bool(daemon.get("running", False))

    return {
        "status": "ok",
        "service": "binance-ohlcv-cacher",
        "version": APP_VERSION,
        "market": state.get("market", "futures"),
        "intervals": list(state.get("intervals", [])),
        "watchlist_count": len(state.get("symbols", [])),
        "daemon": {
            "enabled": daemon_enabled,
            "running": daemon_enabled and bg_running,
            "pid": daemon.get("pid") if daemon_enabled else None,
            "started_at_utc": daemon.get("started_at_utc") if daemon_enabled else None,
        },
        "websocket": ws_info,
        "local_api": {"running": api_running, "port": shared_port},
        "mcp_server": {"running": mcp_running, "port": shared_port},
        "sse": {"running": sse_running, "port": shared_port},
    }
