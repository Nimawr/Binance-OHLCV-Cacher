#!/usr/bin/env python3
"""
Binance OHLCV Interactive CLI & WebSocket Cache Sync (Zero-Dependency)

Usage:
    python3 main.py
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from ohlcv.ui.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
