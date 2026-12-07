"""Modular Binance OHLCV Interactive CLI & WebSocket Cache Sync package."""

from .core.config import APP_VERSION
from .ui.cli import main

__version__ = APP_VERSION
__all__ = ["__version__", "main"]
