"""Terminal UI entrypoint."""

from __future__ import annotations

from types import SimpleNamespace
from typing import List, Optional

from ..core.config import DEFAULT_CACHE_DIR, DEFAULT_CACHE_LIMIT
from .tui import _InteractiveShell


def main(_argv: Optional[List[str]] = None) -> int:
    defaults = SimpleNamespace(
        market="futures",
        intervals=None,
        cache_dir=DEFAULT_CACHE_DIR,
        cache_limit=DEFAULT_CACHE_LIMIT,
        proxy=None,
        timeout=15,
    )
    return _InteractiveShell(defaults, market_explicit=False).run()


if __name__ == "__main__":
    raise SystemExit(main())
