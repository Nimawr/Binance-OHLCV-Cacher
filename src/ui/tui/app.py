"""Main interactive TUI shell entry and state/wake-pipe coordination."""

from __future__ import annotations

import argparse
import os
import signal
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.cache import _load_interactive_state, _save_interactive_state
from network.net_status import NetworkStatusMonitor
from network.websocket import _BackgroundSyncManager
from services.api import _LocalApiServerManager
from services.daemon import (
    clear_tui_pid,
    get_daemon_status,
    stop_daemon,
    write_tui_pid,
)
from services.daemon.live import read_watchlist_ticks, watchlist_listener
from services.mcp.server import DEFAULT_MCP_PORT, _McpServerManager
from .settings import _SettingsMixin
from .terminal import (
    APP_GITHUB_URL,
    APP_HEADER_TITLE,
    APP_TITLE,
    BRIGHT_CYAN,
    BRIGHT_GREEN,
    DIM,
    RESET,
    _enter_alt_screen,
    _exit_alt_screen,
    _read_key,
    _set_terminal_title,
    _wait_key_timeout,
)
from .watchlist import _WatchlistMixin
from .widgets import _WidgetsMixin


class _InteractiveShell(_WidgetsMixin, _WatchlistMixin, _SettingsMixin):
    """Colored arrow-key Terminal UI (TUI) for interactive watchlist and sync management."""

    def __init__(self, args: argparse.Namespace, market_explicit: bool) -> None:
        self.args = args
        self.market_explicit = market_explicit
        self.cache_dir = args.cache_dir
        self.timeout = args.timeout
        self._started_at = time.monotonic()
        self._state_lock = threading.RLock()
        self._state_path = Path(self.cache_dir) / "state.json"
        self.state = _load_interactive_state(self.cache_dir, args, market_explicit)
        self.proxy = self.state.get("proxy")
        try:
            self._state_mtime = self._state_path.stat().st_mtime if self._state_path.is_file() else 0.0
        except OSError:
            self._state_mtime = 0.0
        self.cache_limit = int(self.state.get("cache_limit", args.cache_limit))
        self._backfill_status: Optional[str] = None
        self._live_listener: Optional[Any] = None
        self._daemon_ticks: Dict[str, Any] = {}
        self._daemon_live_msgs: int = 0
        self._wake_event = threading.Event()
        self._wake_r_fd: Optional[int] = None
        self._wake_w_fd: Optional[int] = None
        if os.name != "nt":
            try:
                r_fd, w_fd = os.pipe()
                os.set_blocking(r_fd, False)
                os.set_blocking(w_fd, False)
                self._wake_r_fd = r_fd
                self._wake_w_fd = w_fd
            except OSError:
                self._wake_r_fd = None
                self._wake_w_fd = None
        self.bg = _BackgroundSyncManager(self._sync_params, on_ws_event=self._notify_ui_wake)
        self.api_server = _LocalApiServerManager(self._sync_params, get_bg=lambda: self.bg)
        self.mcp_server = _McpServerManager(self._sync_params)
        self.net_monitor = NetworkStatusMonitor(on_update=self._notify_ui_wake)

    def _notify_ui_wake(self) -> None:
        self._wake_event.set()
        if self._wake_w_fd is not None:
            try:
                os.write(self._wake_w_fd, b"1")
            except OSError:
                pass

    def _drain_ui_wake(self) -> None:
        self._wake_event.clear()
        if self._wake_r_fd is not None:
            while True:
                try:
                    chunk = os.read(self._wake_r_fd, 4096)
                    if not chunk:
                        break
                except OSError:
                    break
        if self._live_listener is not None:
            live_msgs = read_watchlist_ticks(self._live_listener, self._daemon_ticks)
            if live_msgs is not None:
                self._daemon_live_msgs = max(self._daemon_live_msgs, live_msgs)

    def _close_wake_pipe(self) -> None:
        for attr in ("_wake_r_fd", "_wake_w_fd"):
            fd = getattr(self, attr, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, None)

    def _ui_refresh_config(self) -> Tuple[str, float]:
        with self._state_lock:
            mode = str(self.state.get("ui_refresh_mode", "timer")).lower()
            if mode not in ("ws", "timer", "manual"):
                mode = "timer"
            try:
                sec = float(self.state.get("ui_refresh_sec", 1.0))
            except (TypeError, ValueError):
                sec = 1.0
            sec = max(0.1, min(3600.0, sec))
            return mode, sec

    def _format_refresh_label(self) -> str:
        mode, sec = self._ui_refresh_config()
        if mode == "ws":
            return "Live (WS Message)"
        if mode == "manual":
            return "Manual (Keypress)"
        return f"Timer ({sec:g}s)"

    def _refresh_hint_prefix(self, mode: str, sec: float) -> str:
        return ""

    def _wait_live_key(self, mode: str, sec: float, keep_tty_mode: bool = False) -> Optional[str]:
        if mode == "manual":
            return _read_key()
        if mode == "ws":
            return _wait_key_timeout(
                1.0,
                wake_fd=self._wake_r_fd,
                wake_event=self._wake_event,
                keep_tty_mode=keep_tty_mode,
                wake_socket=self._live_listener,
            )
        return _wait_key_timeout(sec, keep_tty_mode=keep_tty_mode)

    def _reload_state_if_changed(self) -> None:
        try:
            mtime = self._state_path.stat().st_mtime if self._state_path.is_file() else 0.0
        except OSError:
            return
        with self._state_lock:
            if mtime != self._state_mtime:
                self.state = _load_interactive_state(self.cache_dir, self.args, self.market_explicit)
                self.cache_limit = int(self.state.get("cache_limit", self.args.cache_limit))
                self.proxy = self.state.get("proxy")
                self._state_mtime = mtime

    def _sync_params(self) -> Dict[str, Any]:
        self._reload_state_if_changed()
        with self._state_lock:
            symbols = list(self.state["symbols"])
            has_btc = "BTCUSDT" in symbols
            ratio_enabled = bool(self.state.get("cache_ratio", True)) and has_btc
            return {
                "symbols": symbols,
                "macro_symbols": list(self.state.get("macro_symbols") or []),
                "intervals": list(self.state["intervals"]),
                "market": self.state["market"],
                "cache_ratio": ratio_enabled,
                "cache_dir": self.cache_dir,
                "cache_limit": int(self.state.get("cache_limit", self.cache_limit)),
                "history_depth": str(self.state.get("history_depth", self.cache_limit)),
                "use_archive_downloads": bool(self.state.get("use_archive_downloads", True)),
                "compress_history": bool(self.state.get("compress_history", True)),
                "macro_sync": bool(self.state.get("macro_sync", True)),
                "api_port": int(self.state.get("api_port", 8080)),
                "api_enabled": bool(self.state.get("api_enabled", False)),
                "mcp_port": int(self.state.get("api_port", 8080)),
                "mcp_enabled": bool(self.state.get("mcp_enabled", False)),
                "sse_enabled": bool(self.state.get("sse_enabled", False)),
                "watchlist_show_chg": bool(self.state.get("watchlist_show_chg", True)),
                "watchlist_show_chg_pct": bool(self.state.get("watchlist_show_chg_pct", True)),
                "watchlist_chg_interval": str(self.state.get("watchlist_chg_interval", "1h")),
                "timeout": self.timeout,
                "proxy": self.state.get("proxy"),
            }

    def _save(self) -> None:
        with self._state_lock:
            _save_interactive_state(self.cache_dir, self.state)
            try:
                self._state_mtime = self._state_path.stat().st_mtime if self._state_path.is_file() else 0.0
            except OSError:
                pass

    def run(self) -> int:
        _set_terminal_title(APP_TITLE)
        signal.signal(signal.SIGINT, signal.default_int_handler)
        write_tui_pid(self.cache_dir)

        d_status = get_daemon_status(self.cache_dir)
        if not d_status["running"]:
            want_ws = bool(self.state.get("auto_start_bg", False)) and bool(self.state.get("symbols"))
            want_api = bool(self.state.get("api_enabled", False))
            want_mcp = bool(self.state.get("mcp_enabled", False))
            if want_ws or want_api or want_mcp:
                with self._state_lock:
                    self.state["ws_enabled"] = want_ws
                    self._save()
                self._ensure_daemon_running()

        def _build_main_items() -> List[Tuple[str, str, str]]:
            daemon_on = bool(self.state.get("daemon_mode", False))
            daemon_hint = (
                "Keep running in background after Exit (Enter to turn OFF)"
                if daemon_on
                else "Stop connections on Exit (Enter to turn ON)"
            )
            exit_hint = "Close window (keep Daemon running)" if daemon_on else "Stop connections and quit"

            return [
                ("watchlist", f"Watchlist {DIM}›{RESET}", "View coins, prices, cached TFs & BTC pair status"),
                ("settings", f"Settings {DIM}›{RESET}", "Connection, REST API, MCP, timeframes, cache"),
                ("daemon_toggle", f"{self._status_dot(daemon_on)} Daemon", daemon_hint),
                ("github", "GitHub", "Created by Nima Ramezani • Open repository in browser"),
                ("exit", "Exit", exit_hint),
            ]

        last = 0
        _enter_alt_screen()
        try:
            with watchlist_listener(self.cache_dir) as listener:
                self._live_listener = listener
                try:
                    while True:
                        items = _build_main_items()
                        choice = self._select_menu(
                            APP_HEADER_TITLE,
                            _build_main_items,
                            allow_back=False,
                            initial_index=last,
                            use_ui_refresh=True,
                            section_headers={"watchlist": "Workspace", "github": "Source"},
                            separator_after_keys=["daemon_toggle", "github"],
                            boxed_sections=False,
                            subtitle="Monitor live streams, manage watchlist, and configure services",
                        )
                        if choice in (None, "__EXIT__", "exit"):
                            break
                        last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

                        res: Optional[str] = None
                        if choice == "watchlist":
                            self._view_watchlist()
                        elif choice == "settings":
                            res = self._submenu_settings()
                        elif choice == "github":
                            try:
                                webbrowser.open(APP_GITHUB_URL)
                            except Exception:
                                pass
                        elif choice == "daemon_toggle":
                            with self._state_lock:
                                new_mode = not bool(self.state.get("daemon_mode", False))
                                self.state["daemon_mode"] = new_mode
                                self._save()
                            if new_mode and not get_daemon_status(self.cache_dir)["running"]:
                                params = self._sync_params()
                                if params["symbols"] or self.state.get("api_enabled", False) or self.state.get("mcp_enabled", False):
                                    with self._state_lock:
                                        self.state["ws_enabled"] = bool(params["symbols"])
                                        self._save()
                                    self._ensure_daemon_running()
                        if res == "__EXIT__":
                            break
                finally:
                    self._live_listener = None
        finally:
            _exit_alt_screen()

        keep_daemon = bool(self.state.get("daemon_mode", False))
        clear_tui_pid(self.cache_dir)
        if not keep_daemon and get_daemon_status(self.cache_dir)["running"]:
            stop_daemon(self.cache_dir)
        self.mcp_server.stop()
        self.api_server.stop()
        self.bg.stop()
        self._close_wake_pipe()
        if keep_daemon and get_daemon_status(self.cache_dir)["running"]:
            print(f"{BRIGHT_GREEN}Daemon is running in background. Bye!{RESET}")
        else:
            print(f"{BRIGHT_CYAN}Bye!{RESET}")
        return 0
