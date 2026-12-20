"""Shared runtime context for the local REST API server."""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.cache import _load_interactive_state
from core.config import DEFAULT_CACHE_DIR, DEFAULT_CACHE_LIMIT, ms_to_iso
from network.websocket import _BackgroundSyncManager
from network.websocket.sync_manager import register_tick_listener
from .stream import DEFAULT_BROADCASTER, StreamBroadcaster


class _LocalApiContext:
    """Shared state and helpers for HTTP request handlers."""

    def __init__(
        self,
        args: argparse.Namespace,
        market_explicit: bool,
        with_ws: bool = True,
    ) -> None:
        self.args = args
        self.market_explicit = market_explicit
        self.cache_dir = str(getattr(args, "cache_dir", DEFAULT_CACHE_DIR))
        self.timeout = int(getattr(args, "timeout", 15))
        self.proxy = getattr(args, "proxy", None)
        self.started_at = time.monotonic()
        self.started_at_utc = ms_to_iso(int(time.time() * 1000))
        self._wl_path = Path(self.cache_dir) / "state.json"
        self._state_mtime: float = -1.0
        self._state = _load_interactive_state(self.cache_dir, args, market_explicit)
        self.broadcaster: StreamBroadcaster = DEFAULT_BROADCASTER
        register_tick_listener(self.broadcaster.publish)
        self.bg: Optional[_BackgroundSyncManager] = None
        if with_ws and self._state.get("symbols"):
            self.bg = _BackgroundSyncManager(self.get_params)

    def get_state(self) -> Dict[str, Any]:
        try:
            mtime = self._wl_path.stat().st_mtime if self._wl_path.is_file() else 0.0
            if mtime != self._state_mtime:
                self._state = _load_interactive_state(self.cache_dir, self.args, self.market_explicit)
                self._state_mtime = mtime
        except Exception:
            pass
        return self._state

    def get_params(self) -> Dict[str, Any]:
        st = self.get_state()
        symbols = list(st.get("symbols", []))
        return {
            "market": st["market"],
            "intervals": list(st["intervals"]),
            "symbols": symbols,
            "macro_symbols": list(st.get("macro_symbols") or []),
            "cache_ratio": bool(st.get("cache_ratio", True)) and ("BTCUSDT" in symbols),
            "cache_dir": self.cache_dir,
            "cache_limit": int(st.get("cache_limit", getattr(self.args, "cache_limit", DEFAULT_CACHE_LIMIT))),
            "api_port": int(st.get("api_port", 8080)),
            "api_enabled": bool(st.get("api_enabled", False)),
            "mcp_enabled": bool(st.get("mcp_enabled", False)),
            "sse_enabled": bool(st.get("sse_enabled", False)),
            "timeout": self.timeout,
            "proxy": st.get("proxy"),
        }
