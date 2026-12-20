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
    is_macro_symbol,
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
        if not entry.is_dir():
            continue
        if any(sub.is_dir() and ((sub / "manifest.json").is_file() or any(sub.glob("*.json"))) for sub in entry.iterdir()):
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
                macro_symbols = []
                for s in data.get("symbols", []):
                    sym = normalize_symbol(str(s))
                    if is_macro_symbol(sym):
                        if sym not in macro_symbols:
                            macro_symbols.append(sym)
                    elif sym not in symbols:
                        symbols.append(sym)
                if "macro_symbols" in data and isinstance(data["macro_symbols"], list):
                    for s in data["macro_symbols"]:
                        sym = normalize_symbol(str(s))
                        if sym and sym not in macro_symbols:
                            macro_symbols.append(sym)
                else:
                    macro_symbols = _discover_cached_symbols(cache_dir, "macro") or [
                        "BTC.D", "USDT.D", "TOTAL", "TOTAL2", "TOTAL3",
                    ]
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
                if cache_limit <= 0:
                    cache_limit = DEFAULT_CACHE_LIMIT
                cache_limit = min(10_000, cache_limit)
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
                    "history_depth": str(data.get("history_depth") or ("max" if cache_limit <= 0 else str(cache_limit))),
                    "use_archive_downloads": bool(data.get("use_archive_downloads", True)),
                    "compress_history": bool(data.get("compress_history", True)),
                    "api_port": api_port,
                    "api_enabled": bool(data.get("api_enabled", False)),
                    "mcp_port": api_port,
                    "mcp_enabled": bool(data.get("mcp_enabled", False)),
                    "sse_enabled": bool(data.get("sse_enabled", False)),
                    "ws_enabled": bool(data.get("ws_enabled", True)),
                    "macro_sync": bool(data.get("macro_sync", True)),
                    "daemon_mode": bool(data.get("daemon_mode", False)),
                    "watchlist_show_chg": bool(data.get("watchlist_show_chg", True)),
                    "watchlist_show_chg_pct": bool(data.get("watchlist_show_chg_pct", True)),
                    "watchlist_chg_interval": str(data.get("watchlist_chg_interval", "1h")),
                    "proxy": proxy,
                    "symbols": symbols,
                    "macro_symbols": macro_symbols,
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
    macro_symbols = _discover_cached_symbols(cache_dir, "macro") or [
        "BTC.D", "USDT.D", "TOTAL", "TOTAL2", "TOTAL3",
    ]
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
        "history_depth": str(DEFAULT_CACHE_LIMIT),
        "use_archive_downloads": True,
        "compress_history": True,
        "api_port": 8080,
        "api_enabled": False,
        "mcp_port": 8080,
        "mcp_enabled": False,
        "sse_enabled": False,
        "ws_enabled": True,
        "macro_sync": True,
        "daemon_mode": False,
        "watchlist_show_chg": True,
        "watchlist_show_chg_pct": True,
        "watchlist_chg_interval": "1h",
        "proxy": default_proxy,
        "symbols": symbols,
        "macro_symbols": macro_symbols,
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
        "cache_limit": max(1, min(10_000, int(state.get("cache_limit", DEFAULT_CACHE_LIMIT) or DEFAULT_CACHE_LIMIT))),
        "history_depth": str(state.get("history_depth", state.get("cache_limit", DEFAULT_CACHE_LIMIT))),
        "use_archive_downloads": bool(state.get("use_archive_downloads", True)),
        "compress_history": bool(state.get("compress_history", True)),
        "api_port": int(state.get("api_port", 8080)),
        "api_enabled": bool(state.get("api_enabled", False)),
        "mcp_port": int(state.get("api_port", 8080)),
        "mcp_enabled": bool(state.get("mcp_enabled", False)),
        "sse_enabled": bool(state.get("sse_enabled", False)),
        "ws_enabled": bool(state.get("ws_enabled", True)),
        "macro_sync": bool(state.get("macro_sync", True)),
        "daemon_mode": bool(state.get("daemon_mode", False)),
        "watchlist_show_chg": bool(state.get("watchlist_show_chg", True)),
        "watchlist_show_chg_pct": bool(state.get("watchlist_show_chg_pct", True)),
        "watchlist_chg_interval": str(state.get("watchlist_chg_interval", "1h")),
        "proxy": state.get("proxy") or None,
        "symbols": state["symbols"],
        "macro_symbols": list(state.get("macro_symbols") or []),
    }
    with _state_write_lock(cache_dir):
        _atomic_write_json(_watchlist_file_path(cache_dir), payload)
