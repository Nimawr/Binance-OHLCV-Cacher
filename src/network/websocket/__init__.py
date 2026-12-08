"""Zero-dependency RFC 6455 TLS WebSocket client and background stream manager package."""

from __future__ import annotations

from .client import _MiniWebSocket
from .sync_manager import _BackgroundSyncManager

__all__ = ["_BackgroundSyncManager", "_MiniWebSocket"]
