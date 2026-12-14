"""Interactive watchlist and settings state persistence (state.json)."""

from __future__ import annotations

import argparse
import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List

from core.config import (
    DEFAULT_CACHE_LIMIT,
    DEFAULT_SYNC_INTERVALS,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
    parse_intervals_arg,
)
from network.proxy import normalize_proxy_url
from .storage import _atomic_write_json, _candle_write_lock


def _watchlist_file_path(cache_dir: str) -> Path:
    return Path(cache_dir) / "state.json"


@contextmanager
def _state_write_lock(cache_dir: str) -> Iterator[None]:
    """Serialize state.json read-modify-write transactions across TUI, daemon, and MCP."""
    with _candle_write_lock(_watchlist_file_path(cache_dir)):
        yield


def _discover_cached_symbols(cache_dir: str, market: str) -> List[str]:
    market_dir = Path(cache_dir) / market.strip().lower()
    if not market_dir.is_dir():
        return []
    symbols: List[str] = []
    for entry in sorted(market_dir.iterdir()):
        if entry.is_dir() and any(entry.glob("*.json")):
            symbols.append(entry.name.upper())
    if "BTCUSDT" in symbols:
        symbols.remove("BTCUSDT")
        symbols.insert(0, "BTCUSDT")
    return symbols


def _load_interactive_state(cache_dir: str, args: argparse.Namespace, market_explicit: bool) -> Dict[str, Any]:
    wl_path = _watchlist_file_path(cache_dir)
    if wl_path.exists():
        try:
            with open(wl_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                market = args.market if market_explicit else str(data.get("market") or args.market).lower()
                if market not in ("spot", "futures"):
                    market = "futures"
                intervals = list(parse_intervals_arg(args.intervals)) if args.intervals else [
                    normalize_interval(iv) for iv in data.get("intervals", DEFAULT_SYNC_INTERVALS)
                ]
                symbols = []
                for s in data.get("symbols", []):
                    sym = normalize_symbol(str(s))
                    if sym not in symbols:
                        symbols.append(sym)
                refresh_mode = str(data.get("ui_refresh_mode") or "timer").lower()
                if refresh_mode not in ("ws", "timer", "manual"):
                    refresh_mode = "timer"
                try:
                    refresh_sec = float(data.get("ui_refresh_sec", 1.0))
                except (TypeError, ValueError):
                    refresh_sec = 1.0
                refresh_sec = max(0.1, min(3600.0, refresh_sec))
                try:
                    raw_limit = data.get("cache_limit", getattr(args, "cache_limit", DEFAULT_CACHE_LIMIT))
                    cache_limit = int(raw_limit)
                except (TypeError, ValueError):
                    cache_limit = DEFAULT_CACHE_LIMIT
                if cache_limit < 0:
                    cache_limit = 0
                try:
                    api_port = int(data.get("api_port", 8080))
                except (TypeError, ValueError):
                    api_port = 8080
                if not (1 <= api_port <= 65535):
                    api_port = 8080
                try:
                    mcp_port = int(data.get("mcp_port", 8081))
                except (TypeError, ValueError):
                    mcp_port = 8081
                if not (1 <= mcp_port <= 65535):
                    mcp_port = 8081
                raw_proxy = getattr(args, "proxy", None)
                if not raw_proxy:
                    raw_proxy = data.get("proxy")
                try:
                    proxy = normalize_proxy_url(raw_proxy)
                except ValueError:
                    proxy = None
                return {
                    "market": market,
                    "intervals": intervals,
                    "cache_ratio": bool(data.get("cache_ratio", True)),
                    "auto_start_bg": bool(data.get("auto_start_bg", False)),
                    "show_home_status": bool(data.get("show_home_status", True)),
                    "ui_refresh_mode": refresh_mode,
                    "ui_refresh_sec": refresh_sec,
                    "cache_limit": cache_limit,
                    "api_port": api_port,
                    "api_enabled": bool(data.get("api_enabled", False)),
                    "mcp_port": mcp_port,
                    "mcp_enabled": bool(data.get("mcp_enabled", False)),
                    "ws_enabled": bool(data.get("ws_enabled", True)),
                    "daemon_mode": bool(data.get("daemon_mode", False)),
                    "proxy": proxy,
                    "symbols": symbols,
                }
        except Exception:
            pass

    market = args.market
    if not market_explicit:
        futures_syms = _discover_cached_symbols(cache_dir, "futures")
        spot_syms = _discover_cached_symbols(cache_dir, "spot")
        if futures_syms and not spot_syms:
            market = "futures"
        elif not futures_syms and not spot_syms:
            market = "futures"

    symbols = _discover_cached_symbols(cache_dir, market)
    intervals = list(parse_intervals_arg(args.intervals))
    try:
        default_proxy = normalize_proxy_url(getattr(args, "proxy", None))
    except ValueError:
        default_proxy = None
    state = {
        "market": market,
        "intervals": intervals,
        "cache_ratio": True,
        "auto_start_bg": False,
        "show_home_status": True,
        "ui_refresh_mode": "timer",
        "ui_refresh_sec": 1.0,
        "cache_limit": int(getattr(args, "cache_limit", DEFAULT_CACHE_LIMIT)),
        "api_port": 8080,
        "api_enabled": False,
        "mcp_port": 8081,
        "mcp_enabled": False,
        "ws_enabled": True,
        "daemon_mode": False,
        "proxy": default_proxy,
        "symbols": symbols,
    }
    _save_interactive_state(cache_dir, state)
    return state


def _save_interactive_state(cache_dir: str, state: Dict[str, Any]) -> None:
    payload = {
        "updated_at_utc": ms_to_iso(int(time.time() * 1000)),
        "market": state["market"],
        "intervals": state["intervals"],
        "cache_ratio": state.get("cache_ratio", True),
        "auto_start_bg": bool(state.get("auto_start_bg", False)),
        "show_home_status": bool(state.get("show_home_status", True)),
        "ui_refresh_mode": str(state.get("ui_refresh_mode", "timer")),
        "ui_refresh_sec": float(state.get("ui_refresh_sec", 1.0)),
        "cache_limit": int(state.get("cache_limit", DEFAULT_CACHE_LIMIT)),
        "api_port": int(state.get("api_port", 8080)),
        "api_enabled": bool(state.get("api_enabled", False)),
        "mcp_port": int(state.get("mcp_port", 8081)),
        "mcp_enabled": bool(state.get("mcp_enabled", False)),
        "ws_enabled": bool(state.get("ws_enabled", True)),
        "daemon_mode": bool(state.get("daemon_mode", False)),
        "proxy": state.get("proxy") or None,
        "symbols": state["symbols"],
    }
    with _state_write_lock(cache_dir):
        _atomic_write_json(_watchlist_file_path(cache_dir), payload)
