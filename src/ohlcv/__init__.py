"""Modular Binance OHLCV Interactive CLI & WebSocket Cache Sync package."""

from .cli import main
from .config import APP_VERSION

__version__ = APP_VERSION
__all__ = ["__version__", "main"]
