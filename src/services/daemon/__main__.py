"""CLI entrypoint for `python3 -m services.daemon`."""

from __future__ import annotations

import argparse

from core.config import DEFAULT_CACHE_DIR, DEFAULT_CACHE_LIMIT
from .runner import run_daemon_foreground


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    parser.add_argument("--market", default=None)
    parser.add_argument("--intervals", default=None)
    parser.add_argument("--proxy", default=None)
    parser.add_argument("--cache-limit", type=int, default=DEFAULT_CACHE_LIMIT)
    parser.add_argument("--timeout", type=int, default=15)
    ns = parser.parse_args()
    mkt_explicit = ns.market is not None
    if ns.market is None:
        ns.market = "futures"
    return run_daemon_foreground(ns, market_explicit=mkt_explicit)


if __name__ == "__main__":
    raise SystemExit(main())
