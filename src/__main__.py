"""Allow running the package via `PYTHONPATH=src python3 -m src` or `python3 main.py`."""

from __future__ import annotations

from .ui.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
