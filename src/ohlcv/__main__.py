"""Allow running the package via `python3 -m ohlcv`."""

from __future__ import annotations

from .ui.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
