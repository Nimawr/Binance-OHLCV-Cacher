"""Status box and Settings submenus (Connection, Local API, MCP Server, General)."""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import time
from typing import Any, List, Optional, Tuple

from core.cache import (
    backfill_symbol_history,
    cleanup_orphaned_cache,
    format_bytes,
    get_cache_stats,
    get_current_rss_bytes,
    get_historical_inventory,
    prune_history_before,
    repair_watchlist_gaps,
    resolve_history_target_ms,
)
from core.config import parse_intervals_arg, utc_iso_to_local
from network.proxy import get_system_http_proxy, normalize_proxy_url
from services.daemon import (
    get_daemon_status,
    read_daemon_live_status,
    start_daemon_background,
)
from services.mcp.server import DEFAULT_MCP_PORT
from .terminal import (
    BOLD,
    BRIGHT_CYAN,
    BRIGHT_GREEN,
    BRIGHT_RED,
    BRIGHT_YELLOW,
    DIM,
    GREEN,
    RED,
    RESET,
    WHITE,
    YELLOW,
    _C,
    _clear_screen,
    _format_duration,
    _pause,
    _read_key,
)


class _SettingsMixin:
    """Status rendering and Settings menus for _InteractiveShell."""

    @staticmethod
    def _status_dot(active: bool) -> str:
        return _C.wrap("●", BRIGHT_GREEN) if active else _C.wrap("●", _C._code("\x1b[38;5;242m"))

    def _monitor_lines(self, refresh_config: Optional[Tuple[str, float]] = None) -> List[str]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        if d_status["running"] and d_live and isinstance(d_live.get("ws"), dict):
            st = d_live["ws"]
        else:
            st = self.bg.status_dict()
        params = self._sync_params()
        state_txt = (
            _C.wrap("LIVE", BRIGHT_GREEN, BOLD)
            if (st.get("running") and st.get("connected"))
            else (_C.wrap("CONNECTING", BRIGHT_YELLOW, BOLD) if st.get("running") else _C.wrap("STOPPED", YELLOW))
        )
        ws_uptime = _format_duration(st.get("ws_uptime_sec"))

        if d_status["running"] and d_live and d_live.get("uptime_sec") is not None:
            cli_uptime = _format_duration(float(d_live["uptime_sec"]))
        else:
            cli_uptime = _format_duration(time.monotonic() - self._started_at)

        api_port = int(params.get("api_port", 8080))
        if d_status["running"] and d_live is not None:
            api_is_on = bool(d_live.get("api_running", False))
            shown_port = int(d_live.get("api_port", api_port))
        else:
            api_is_on = self.api_server.running
            shown_port = self.api_server.port if api_is_on else api_port

        api_txt = _C.wrap(f"API:{shown_port}", BRIGHT_GREEN, BOLD) if api_is_on else _C.wrap(f"API:{shown_port}", DIM)

        mcp_port = int(params.get("mcp_port", DEFAULT_MCP_PORT))
        if d_status["running"] and d_live is not None:
            mcp_is_on = bool(d_live.get("mcp_running", False))
            shown_mcp_port = int(d_live.get("mcp_port", mcp_port))
        else:
            mcp_is_on = self.mcp_server.running
            shown_mcp_port = self.mcp_server.port if mcp_is_on else mcp_port
        mcp_txt = (
            _C.wrap(f"MCP:{shown_mcp_port}", BRIGHT_GREEN, BOLD)
            if mcp_is_on
            else _C.wrap(f"MCP:{shown_mcp_port}", DIM)
        )

        daemon_mode = bool(self.state.get("daemon_mode", False))
        if daemon_mode and d_status["running"]:
            daemon_txt = f"{_C.wrap('Daemon', BRIGHT_GREEN, BOLD)} {DIM}({d_status['pid']}){RESET}"
        elif daemon_mode:
            daemon_txt = _C.wrap("Daemon", BRIGHT_GREEN, BOLD)
        else:
            daemon_txt = _C.wrap("Daemon", DIM)

        if d_status["running"] and d_live and d_live.get("ram_bytes") is not None:
            ram_bytes = int(d_live["ram_bytes"])
        else:
            ram_bytes = get_current_rss_bytes()
        cache_ram_bytes = int(st.get("cache_ram_bytes", 0) or 0)
        ram_val = _C.wrap(format_bytes(ram_bytes), BRIGHT_CYAN)
        bar_pfx = f"  {DIM}│{RESET} "
        proc_line = f"{bar_pfx}{DIM}Process   :{RESET} {DIM}Uptime{RESET} {WHITE}{cli_uptime}{RESET} {DIM}•{RESET} {DIM}RAM:{RESET} {ram_val}"
        if cache_ram_bytes > 0:
            proc_line += f" {DIM}•{RESET} {DIM}Cache:{RESET} {WHITE}{format_bytes(cache_ram_bytes)}{RESET}"

        shown_msgs = max(int(st.get("messages", 0)), int(getattr(self, "_daemon_live_msgs", 0) or 0))
        conn_line = (
            f"{bar_pfx}{DIM}Connection:{RESET} {state_txt} {DIM}({ws_uptime}){RESET} {DIM}•{RESET} "
            f"{DIM}Msgs:{RESET} {BRIGHT_CYAN}{shown_msgs}{RESET}"
        )
        services_line = f"{bar_pfx}{DIM}Services  :{RESET} {api_txt} {DIM}•{RESET} {mcp_txt} {DIM}•{RESET} {daemon_txt}"
        mkt = str(params["market"]).upper()
        tfs = ",".join(params["intervals"])
        coins_cnt = len(params["symbols"])
        cfg_line = f"{bar_pfx}{DIM}Config    :{RESET} {_C.wrap(f'{mkt} • {tfs} • {coins_cnt} coins', DIM)}"
        ws_connected = bool(st.get("running") and st.get("connected"))
        net_snap = (
            self.net_monitor.get_snapshot(proxy=self.proxy, ws_connected=ws_connected)
            if hasattr(self, "net_monitor")
            else None
        )
        net_line: Optional[str] = None
        if net_snap is not None:
            online = net_snap.get("online")
            if online is None:
                net_parts = [_C.wrap("Checking...", DIM)]
            elif not online:
                net_parts = [_C.wrap("OFFLINE", RED, BOLD)]
            else:
                net_parts = [_C.wrap("ONLINE", BRIGHT_GREEN, BOLD)]
                ip = net_snap.get("ip")
                cc = net_snap.get("country")
                if ip:
                    ip_str = _C.wrap(str(ip), BRIGHT_CYAN)
                    if cc:
                        ip_str += f" {DIM}({cc}){RESET}"
                    net_parts.append(ip_str)

            if self.proxy:
                net_parts.append(f"{DIM}Proxy:{RESET} {BRIGHT_CYAN}{self.proxy}{RESET}")
            else:
                sys_proxy = get_system_http_proxy()
                if sys_proxy:
                    net_parts.append(f"{DIM}Proxy:{RESET} {DIM}{sys_proxy} (sys){RESET}")

            net_val = f" {DIM}•{RESET} ".join(net_parts)
            net_line = f"{bar_pfx}{DIM}Network   :{RESET} {net_val}"

        border_w = self._box_inner_width() + 4
        lines = [
            f"  {BRIGHT_CYAN}{BOLD}Monitor{RESET}",
            proc_line,
        ]
        if net_line is not None:
            lines.append(net_line)
        lines.extend([
            conn_line,
            services_line,
            cfg_line,
        ])
        bf_status = getattr(self, "_backfill_status", None)
        if bf_status:
            lines.append(f"{bar_pfx}{DIM}Backfill:{RESET} {BRIGHT_YELLOW}{bf_status}{RESET}")
        if st.get("last_error"):
            err_msg = str(st["last_error"])
            max_err = max(40, border_w - 14)
            if len(err_msg) > max_err:
                err_msg = err_msg[: max_err - 3] + "..."
            lines.append(f"{bar_pfx}{BRIGHT_RED}Error :{RESET} {RED}{err_msg}{RESET}")
        return lines

    def _submenu_ui_refresh(self) -> Optional[str]:
        while True:
            cur_mode, cur_sec = self._ui_refresh_config()

            def _mark(active: bool, text: str) -> str:
                return f"{text} [ACTIVE]" if active else text

            items = [
                (
                    "ws",
                    _mark(cur_mode == "ws", "Live (Every WS Message)"),
                    "Redraw immediately on WS message (1s fallback if disconnected)",
                ),
                (
                    "timer:0.5",
                    _mark(cur_mode == "timer" and abs(cur_sec - 0.5) < 1e-6, "Timer: 0.5s (Fast)"),
                    "Refresh screen every 0.5 seconds",
                ),
                (
                    "timer:1",
                    _mark(cur_mode == "timer" and abs(cur_sec - 1.0) < 1e-6, "Timer: 1s (Default)"),
                    "Refresh screen every 1 second",
                ),
                (
                    "timer:2",
                    _mark(cur_mode == "timer" and abs(cur_sec - 2.0) < 1e-6, "Timer: 2s"),
                    "Refresh screen every 2 seconds",
                ),
                (
                    "timer:5",
                    _mark(cur_mode == "timer" and abs(cur_sec - 5.0) < 1e-6, "Timer: 5s"),
                    "Refresh screen every 5 seconds",
                ),
                (
                    "timer:custom",
                    _mark(
                        cur_mode == "timer" and all(abs(cur_sec - p) >= 1e-6 for p in (0.5, 1.0, 2.0, 5.0)),
                        "Timer: Custom...",
                    ),
                    "Enter custom interval in seconds (0.1 - 3600)",
                ),
                (
                    "manual",
                    _mark(cur_mode == "manual", "Manual (Keypress Only)"),
                    "No auto-refresh; press 'r' or navigate to refresh",
                ),
                ("back", "Back", "Return to Settings"),
            ]

            if cur_mode == "ws":
                initial_idx = 0
            elif cur_mode == "manual":
                initial_idx = 6
            elif abs(cur_sec - 0.5) < 1e-6:
                initial_idx = 1
            elif abs(cur_sec - 1.0) < 1e-6:
                initial_idx = 2
            elif abs(cur_sec - 2.0) < 1e-6:
                initial_idx = 3
            elif abs(cur_sec - 5.0) < 1e-6:
                initial_idx = 4
            else:
                initial_idx = 5

            choice = self._select_menu(
                "Home  ›  Settings  ›  Screen Refresh",
                items,
                allow_back=True,
                initial_index=initial_idx,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None

            if choice == "ws":
                with self._state_lock:
                    self.state["ui_refresh_mode"] = "ws"
                    self._save()
                return None
            if choice == "manual":
                with self._state_lock:
                    self.state["ui_refresh_mode"] = "manual"
                    self._save()
                return None
            if choice == "timer:custom":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Screen Refresh  ›  Custom Timer")
                print(f"\n  {DIM}Current: {self._format_refresh_label()}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}Interval in seconds (0.1 - 3600, e.g. 0.25 or 3):{RESET} ").strip()
                    if raw:
                        val = float(raw)
                        if not (0.1 <= val <= 3600.0):
                            raise ValueError("Interval must be between 0.1 and 3600 seconds.")
                        with self._state_lock:
                            self.state["ui_refresh_mode"] = "timer"
                            self.state["ui_refresh_sec"] = val
                            self._save()
                        print(f"  {GREEN}Updated refresh timer:{RESET} {val:g}s")
                        _pause()
                        return None
                except (KeyboardInterrupt, EOFError):
                    pass
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()
            elif choice.startswith("timer:"):
                val = float(choice.split(":", 1)[1])
                with self._state_lock:
                    self.state["ui_refresh_mode"] = "timer"
                    self.state["ui_refresh_sec"] = val
                    self._save()
                return None

    def _build_settings_root_items(self) -> List[Tuple[str, str, str]]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        ws_on = bool((d_live or {}).get("ws", {}).get("running", False)) if d_status["running"] else self.bg.running
        params = self._sync_params()
        ws_txt = _C.wrap("LIVE", BRIGHT_GREEN, BOLD) if ws_on else _C.wrap("OFF", RED)

        api_port = int(self.state.get("api_port", 8080))
        if d_status["running"]:
            api_on = bool((d_live or {}).get("api_running", self.state.get("api_enabled", False)))
            shown_port = int((d_live or {}).get("api_port", api_port))
        else:
            api_on = self.api_server.running
            shown_port = self.api_server.port if api_on else api_port
        api_txt = _C.wrap(f"ON :{shown_port}", BRIGHT_GREEN, BOLD) if api_on else _C.wrap(f"OFF (:{shown_port})", RED)

        mcp_port = int(self.state.get("mcp_port", DEFAULT_MCP_PORT))
        if d_status["running"]:
            mcp_on = bool((d_live or {}).get("mcp_running", self.state.get("mcp_enabled", False)))
            shown_mcp_port = int((d_live or {}).get("mcp_port", mcp_port))
        else:
            mcp_on = self.mcp_server.running
            shown_mcp_port = self.mcp_server.port if mcp_on else mcp_port
        mcp_txt = (
            _C.wrap(f"ON :{shown_mcp_port}", BRIGHT_GREEN, BOLD)
            if mcp_on
            else _C.wrap(f"OFF (:{shown_mcp_port})", RED)
        )

        rf_mode, rf_sec = self._ui_refresh_config()
        rf_txt = "WS" if rf_mode == "ws" else ("Manual" if rf_mode == "manual" else f"{rf_sec:g}s")
        cur_limit = int(self.state.get("cache_limit", self.cache_limit))
        if cur_limit <= 0:
            cur_limit = 1000
        lim_txt = str(cur_limit)
        use_archive = bool(self.state.get("use_archive_downloads", True))
        compress_hist = bool(self.state.get("compress_history", True))
        macro_sync = bool(self.state.get("macro_sync", True))
        stats = get_cache_stats(self.cache_dir, market=params["market"], watchlist_symbols=params["symbols"])
        cache_txt = format_bytes(stats.get("market_bytes", 0))

        return [
            ("connection", f"{self._status_dot(ws_on)} Connection {DIM}›{RESET}", "WebSocket stream, auto-start, HTTP proxy"),
            ("local_api", f"{self._status_dot(api_on)} Local API (:{shown_port}) {DIM}›{RESET}", "Start/stop local REST API server & configure port"),
            ("mcp_server", f"{self._status_dot(mcp_on)} MCP Server (:{shown_mcp_port}) {DIM}›{RESET}", "Start/stop local MCP HTTP server & configure port"),
            ("macro_sync", f"{self._status_dot(macro_sync)} CRYPTOCAP Sync", "Stream & repair macro indices from TradingView"),
            ("historical", f"Cache & History ({cache_txt}) {DIM}›{RESET}", f"RAM ({lim_txt}) • Inventory, backfill, prune, BTC pair, gaps"),
            ("general", f"General {DIM}›{RESET}", f"{params['market']} • Timeframes • Refresh ({rf_txt}) • Monitor, Watchlist"),
            ("back", "Back", "Return to Main Menu"),
        ]

    def _build_connection_settings_items(self) -> List[Tuple[str, str, str]]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None

        ws_on = bool((d_live or {}).get("ws", {}).get("running", False)) if d_status["running"] else self.bg.running
        bg_label = "Disconnect WebSocket" if ws_on else "Connect WebSocket"
        bg_hint = (
            "Pause WebSocket stream in background daemon"
            if d_status["running"] and ws_on
            else ("Stop WebSocket background stream" if ws_on else "Stream live klines via Binance WebSocket")
        )
        with self._state_lock:
            auto_start = bool(self.state.get("auto_start_bg", False))
        if self.proxy:
            proxy_val = _C.wrap(self.proxy, BRIGHT_CYAN)
        else:
            sys_proxy = get_system_http_proxy()
            proxy_val = _C.wrap(f"Auto ({sys_proxy})", DIM) if sys_proxy else _C.wrap("(none)", DIM)
        return [
            ("bg_toggle", f"{self._status_dot(ws_on)} {bg_label}", bg_hint),
            ("auto_start", f"{self._status_dot(auto_start)} Auto-Start on Launch", "Start WebSocket sync automatically when CLI opens"),
            ("proxy", f"HTTP Proxy: {proxy_val} {DIM}›{RESET}", "Set or clear HTTP/HTTPS proxy"),
            ("back", "Back", "Return to Settings"),
        ]

    def _build_service_settings_items(
        self,
        *,
        label: str,
        enabled_key: str,
        port_key: str,
        default_port: int,
        live_running_key: str,
        live_port_key: str,
        mgr: Any,
        url_suffix: str = "",
    ) -> List[Tuple[str, str, str]]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        with self._state_lock:
            port = int(self.state.get(port_key, default_port))
        if d_status["running"]:
            running = bool((d_live or {}).get(live_running_key, self.state.get(enabled_key, False)))
            shown_port = int((d_live or {}).get(live_port_key, port))
        else:
            running = mgr.running
            shown_port = mgr.port if running else port
        state_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if running else _C.wrap("OFF", RED)
        hint = (
            f"Listening on http://127.0.0.1:{shown_port}{url_suffix} (Enter to stop)"
            if running
            else f"Start {label} on http://127.0.0.1:{port}{url_suffix}"
        )
        return [
            ("toggle", f"{self._status_dot(running)} {label}", hint),
            ("port", f"{label} Port: {_C.wrap(str(port), BRIGHT_CYAN, BOLD)} {DIM}›{RESET}", f"Change {label} port (1-65535)"),
            ("back", "Back", "Return to Settings"),
        ]

    def _submenu_service_settings(
        self,
        *,
        breadcrumb: str,
        label: str,
        enabled_key: str,
        port_key: str,
        default_port: int,
        live_running_key: str,
        live_port_key: str,
        mgr: Any,
        url_suffix: str = "",
    ) -> Optional[str]:
        last = 0
        build_fn = lambda: self._build_service_settings_items(
            label=label,
            enabled_key=enabled_key,
            port_key=port_key,
            default_port=default_port,
            live_running_key=live_running_key,
            live_port_key=live_port_key,
            mgr=mgr,
            url_suffix=url_suffix,
        )
        while True:
            items = build_fn()
            choice = self._select_menu(
                breadcrumb,
                build_fn,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
                section_headers={"toggle": label},
                separator_after_keys=["port"],
                boxed_sections=False,
                subtitle="Start or stop local server and configure listening port",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "toggle":
                d_status = get_daemon_status(self.cache_dir)
                d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
                cur_on = (
                    bool((d_live or {}).get(live_running_key, False))
                    if d_status["running"]
                    else bool(self.state.get(enabled_key, False))
                )
                with self._state_lock:
                    new_en = not cur_on
                    self.state[enabled_key] = new_en
                    if not d_status["running"] and new_en:
                        self.state["ws_enabled"] = bool(self.state.get("auto_start_bg", False))
                    self._save()
                if new_en and not d_status["running"]:
                    self._ensure_daemon_running()
            elif choice == "port":
                with self._state_lock:
                    cur_port = int(self.state.get(port_key, default_port))
                _clear_screen()
                self._render_monitor_header(f"{breadcrumb}  ›  Port")
                print(f"\n  {DIM}Current port: {cur_port}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}New port (1-65535):{RESET} ").strip()
                    if raw:
                        new_port = int(raw)
                        if not (1 <= new_port <= 65535):
                            raise ValueError("Port must be between 1 and 65535.")
                        with self._state_lock:
                            self.state[port_key] = new_port
                            self._save()
                        d_status = get_daemon_status(self.cache_dir)
                        if d_status["running"]:
                            print(f"  {GREEN}{label} port saved ({new_port}); background service will apply it.{RESET}")
                        elif mgr.running:
                            ok = mgr.restart(new_port)
                            if not ok:
                                print(f"  {RED}[WARN] Saved port {new_port}, but restart failed: {mgr.last_error}{RESET}")
                            else:
                                print(f"  {GREEN}{label} restarted on 127.0.0.1:{new_port}{url_suffix}{RESET}")
                        else:
                            print(f"  {GREEN}{label} port set to {new_port}.{RESET}")
                        _pause()
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()

    def _submenu_settings_local_api(self) -> Optional[str]:
        return self._submenu_service_settings(
            breadcrumb="Home  ›  Settings  ›  Local API",
            label="REST API Server",
            enabled_key="api_enabled",
            port_key="api_port",
            default_port=8080,
            live_running_key="api_running",
            live_port_key="api_port",
            mgr=self.api_server,
        )

    def _submenu_settings_mcp(self) -> Optional[str]:
        return self._submenu_service_settings(
            breadcrumb="Home  ›  Settings  ›  MCP Server",
            label="MCP Server",
            enabled_key="mcp_enabled",
            port_key="mcp_port",
            default_port=DEFAULT_MCP_PORT,
            live_running_key="mcp_running",
            live_port_key="mcp_port",
            mgr=self.mcp_server,
            url_suffix="/mcp",
        )

    def _build_general_settings_items(self) -> List[Tuple[str, str, str]]:
        params = self._sync_params()
        mkt = params["market"]
        rf_mode, rf_sec = self._ui_refresh_config()
        if rf_mode == "ws":
            rf_val = _C.wrap("Live (WS Message)", BRIGHT_GREEN, BOLD)
        elif rf_mode == "manual":
            rf_val = _C.wrap("Manual (Keypress)", YELLOW)
        else:
            rf_val = _C.wrap(f"Timer ({rf_sec:g}s)", BRIGHT_CYAN, BOLD)

        has_btc = "BTCUSDT" in params["symbols"]
        if has_btc:
            ratio_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if params["cache_ratio"] else _C.wrap("OFF", RED)
            ratio_label = f"Cache BTC Pair: {ratio_val}"
            ratio_hint = "Press Enter to toggle"
        else:
            ratio_label = f"Cache BTC Pair: {_C.wrap('OFF', DIM)}"
            ratio_hint = "Requires BTCUSDT in watchlist"

        with self._state_lock:
            show_status = bool(self.state.get("show_home_status", True))
        status_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if show_status else _C.wrap("OFF", RED)

        mkt = params["market"]
        mkt_val = _C.wrap(mkt, BRIGHT_GREEN if mkt == "futures" else BRIGHT_CYAN, BOLD)
        tf_val = _C.wrap(",".join(params["intervals"]), YELLOW)

        return [
            ("market", f"Market: {mkt_val} {DIM}›{RESET}", "Switch between futures and spot"),
            ("intervals", f"Timeframes: {tf_val} {DIM}›{RESET}", "Edit tracked timeframes"),
            ("ui_refresh", f"Screen Refresh: {rf_val} {DIM}›{RESET}", "Live on WS message, timer interval, or manual"),
            ("show_status", f"{self._status_dot(show_status)} Show Monitor", "Show compact Monitor box across screens"),
            ("watchlist_chg", f"Watchlist Options {DIM}›{RESET}", "Show CHG and CHG% columns by timeframe"),
            ("back", "Back", "Return to Settings"),
        ]

    def _submenu_cache_limit(self) -> Optional[str]:
        with self._state_lock:
            cur = int(self.state.get("cache_limit", self.cache_limit))

        def _mark(val: int, text: str) -> str:
            return f"{text} {_C.wrap('✓', BRIGHT_GREEN, BOLD)}" if cur == val else text

        choice = self._select_menu(
            "Home  ›  Settings  ›  Candle Limit",
            [
                ("300", _mark(300, "300 candles (default)"), "Balanced speed and minimal disk usage"),
                ("500", _mark(500, "500 candles"), "Extended short-term live window"),
                ("1000", _mark(1000, "1,000 candles"), "Deep live window for indicators"),
                ("custom", "Custom...", "Enter a custom integer between 1 and 10,000"),
                ("back", "Back", ""),
            ],
            allow_back=True,
        )
        if choice == "__EXIT__":
            return "__EXIT__"
        if choice is None or choice == "back":
            return None

        new_limit: Optional[int] = None
        if choice in ("300", "500", "1000"):
            new_limit = int(choice)
        elif choice == "custom":
            _clear_screen()
            self._render_monitor_header("Home  ›  Settings  ›  Candle Limit  ›  Custom")
            print(f"\n  {DIM}Current: {cur}{RESET}")
            try:
                raw = input(f"  {BRIGHT_CYAN}Max live candles per timeframe (1 - 10,000):{RESET} ").strip()
                if raw:
                    val = int(raw)
                    if val < 1 or val > 10_000:
                        raise ValueError("Limit must be between 1 and 10,000.")
                    new_limit = val
            except Exception as exc:
                print(f"  {RED}[ERROR] {exc}{RESET}")
                _pause()
                return None

        if new_limit is not None:
            with self._state_lock:
                self.cache_limit = new_limit
                self.state["cache_limit"] = new_limit
                self.state["history_depth"] = str(new_limit)
                self._save()
        return None

    def _submenu_cache_storage(self) -> Optional[str]:
        while True:
            params = self._sync_params()
            market = params["market"]
            symbols = params["symbols"]
            intervals = params["intervals"]
            stats = get_cache_stats(self.cache_dir, market=market, watchlist_symbols=symbols)
            orphans = stats["orphaned_symbols"]
            orphan_hint = (
                f"Remove {len(orphans)} removed coin(s): {', '.join(orphans[:5])}"
                + ("..." if len(orphans) > 5 else "")
                if orphans
                else "No orphaned coins in current market"
            )
            info_lines = [
                f"  {BRIGHT_CYAN}{BOLD}┌─ Cache Storage ({self.cache_dir}) {'─' * 36}{RESET}",
                f"    {DIM}Total  :{RESET} {WHITE}{stats['total_files']} files{RESET}  {DIM}•{RESET}  {BRIGHT_CYAN}{format_bytes(stats['total_bytes'])}{RESET}",
                f"    {DIM}{market.capitalize():<7}:{RESET} {WHITE}{stats['market_files']} files{RESET}  {DIM}•{RESET}  {BRIGHT_CYAN}{format_bytes(stats['market_bytes'])}{RESET}",
                f"    {DIM}Split  :{RESET} {DIM}Live{RESET} {WHITE}{format_bytes(stats.get('live_bytes', 0))}{RESET}  {DIM}•{RESET}  {DIM}Historical{RESET} {BRIGHT_CYAN}{format_bytes(stats.get('archive_bytes', 0))}{RESET} {DIM}({stats.get('chunk_files', 0)} chunks){RESET}",
                f"    {DIM}Orphans:{RESET} {YELLOW if orphans else DIM}{len(orphans)} symbol(s) ({format_bytes(stats['orphaned_bytes'])}){RESET}",
                f"  {DIM}└{'─' * 68}{RESET}",
            ]
            choice = self._select_menu(
                "Home  ›  Settings  ›  Cache Storage",
                [
                    ("clean_orphans", f"Clean Orphaned Cache ({len(orphans)})", orphan_hint),
                    ("repair_gaps", "Check & Repair Live Gaps", "Scan live cached candles for missing intervals and heal via REST"),
                    ("back", "Back", ""),
                ],
                allow_back=True,
                info_builder=lambda: info_lines,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            if choice == "clean_orphans":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Clean Orphaned Cache")
                if not orphans:
                    print(f"\n  {GREEN}No orphaned cache directories found for {market}.{RESET}")
                    _pause()
                    continue
                print(f"\n  {YELLOW}Orphaned symbols in {market}:{RESET} {', '.join(orphans)}")
                print(f"  {DIM}Files: {stats['orphaned_files']}  •  Size: {format_bytes(stats['orphaned_bytes'])}{RESET}")
                try:
                    confirm = input(f"\n  {BRIGHT_CYAN}Delete these cached files? (y/N):{RESET} ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    confirm = "n"
                if confirm in ("y", "yes"):
                    res = cleanup_orphaned_cache(self.cache_dir, market=market, keep_symbols=symbols)
                    print(
                        f"\n  {GREEN}Cleaned {res['removed_symbols']} symbol(s), "
                        f"{res['removed_files']} file(s), freed {format_bytes(res['freed_bytes'])}.{RESET}"
                    )
                    _pause()
            elif choice == "repair_gaps":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Check & Repair Gaps")
                if not symbols:
                    print(f"\n  {YELLOW}Watchlist is empty.{RESET}")
                    _pause()
                    continue
                print(f"\n  {DIM}Scanning {len(symbols)} symbol(s) across {len(intervals)} timeframe(s)...{RESET}")
                res = repair_watchlist_gaps(
                    symbols=symbols,
                    intervals=intervals,
                    market=market,
                    cache_dir=self.cache_dir,
                    cache_limit=params["cache_limit"],
                    timeout=self.timeout,
                    proxy=self.proxy,
                )
                print(f"  {DIM}Scanned files  :{RESET} {res['scanned_files']}")
                print(f"  {DIM}Time gaps      :{RESET} {res['gaps_found']}")
                print(f"  {DIM}Price anomalies:{RESET} {res.get('anomalies_found', 0)}")
                print(f"  {DIM}Files repaired :{RESET} {res['repaired_files']}")
                print(f"  {DIM}Candles healed :{RESET} {BRIGHT_GREEN}{res['healed_candles']}{RESET}")
                _pause()

    def _ensure_daemon_running(self) -> bool:
        """Start the single background daemon if it is not already running."""
        d_status = get_daemon_status(self.cache_dir)
        if d_status["running"]:
            return True
        params = self._sync_params()
        ns = argparse.Namespace(
            market=params["market"],
            intervals=",".join(params["intervals"]),
            cache_dir=self.cache_dir,
            cache_limit=params["cache_limit"],
            proxy=None,
            timeout=self.timeout,
        )
        return start_daemon_background(ns, market_explicit=True) == 0

    def _submenu_settings_connection(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_connection_settings_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  Connection",
                self._build_connection_settings_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
                section_headers={"bg_toggle": "WebSocket", "proxy": "Network"},
                separator_after_keys=["auto_start", "proxy"],
                boxed_sections=False,
                subtitle="Manage WebSocket stream, auto-start, and HTTP proxy",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "bg_toggle":
                d_status = get_daemon_status(self.cache_dir)
                d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
                cur_ws = bool((d_live or {}).get("ws", {}).get("running", False)) if d_status["running"] else False
                with self._state_lock:
                    self.state["ws_enabled"] = not cur_ws
                    self._save()
                if not cur_ws and not d_status["running"]:
                    self._ensure_daemon_running()
            elif choice == "auto_start":
                with self._state_lock:
                    self.state["auto_start_bg"] = not bool(self.state.get("auto_start_bg", False))
                    self._save()
            elif choice == "proxy":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Connection  ›  HTTP Proxy")
                sys_proxy = get_system_http_proxy()
                cur_label = self.proxy or (f"Auto ({sys_proxy})" if sys_proxy else "(none)")
                print(f"\n  {DIM}Current: {cur_label}{RESET}")
                print(f"  {DIM}Enter URL (e.g. http://127.0.0.1:12334 or 127.0.0.1:12334) or 'off' to clear.{RESET}\n")
                try:
                    raw = input(f"  {BRIGHT_CYAN}Proxy:{RESET} ").strip()
                    if raw.lower() in ("off", "none", "clear"):
                        with self._state_lock:
                            self.state["proxy"] = None
                            self.proxy = None
                            self._save()
                        print(f"  {GREEN}Proxy cleared.{RESET}")
                        _pause()
                    elif raw:
                        normalized = normalize_proxy_url(raw)
                        with self._state_lock:
                            self.state["proxy"] = normalized
                            self.proxy = normalized
                            self._save()
                        print(f"  {GREEN}Proxy set to:{RESET} {self.proxy}")
                        _pause()
                except ValueError as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()
                except (KeyboardInterrupt, EOFError):
                    pass

    def _submenu_settings_general(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_general_settings_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  General",
                self._build_general_settings_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
                section_headers={"market": "Market & Streams", "ui_refresh": "Display"},
                separator_after_keys=["intervals", "watchlist_chg"],
                boxed_sections=False,
                subtitle="Configure market, timeframes, screen refresh, Monitor, and Watchlist",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "market":
                m_choice = self._select_menu(
                    "Home  ›  Settings  ›  General  ›  Select Market",
                    [
                        ("futures", "futures", "Binance USDT-M Perpetual Futures"),
                        ("spot", "spot", "Binance Spot Market"),
                        ("back", "Back", ""),
                    ],
                    allow_back=True,
                )
                if m_choice == "__EXIT__":
                    return "__EXIT__"
                if m_choice in ("spot", "futures"):
                    with self._state_lock:
                        self.state["market"] = m_choice
                        self._save()
            elif choice == "intervals":
                params = self._sync_params()
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  General  ›  Timeframes")
                print(f"\n  {DIM}Current: {','.join(params['intervals'])}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}New timeframes (comma-separated, e.g. 4h,1h,15m,5m,1m):{RESET} ").strip()
                    if raw:
                        ivs = list(parse_intervals_arg(raw))
                        with self._state_lock:
                            self.state["intervals"] = ivs
                            self._save()
                        print(f"  {GREEN}Updated timeframes:{RESET} {','.join(ivs)}")
                        _pause()
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()
            elif choice == "ui_refresh":
                res = self._submenu_ui_refresh()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "show_status":
                with self._state_lock:
                    self.state["show_home_status"] = not bool(self.state.get("show_home_status", True))
                    self._save()
            elif choice == "watchlist_chg":
                res = self._submenu_watchlist_change()
                if res == "__EXIT__":
                    return "__EXIT__"

    def _submenu_watchlist_change(self) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            intervals = params["intervals"]
            with self._state_lock:
                show_chg = bool(self.state.get("watchlist_show_chg", True))
                show_pct = bool(self.state.get("watchlist_show_chg_pct", True))
                cur_iv = str(self.state.get("watchlist_chg_interval", "1h"))
            if cur_iv not in intervals and intervals:
                cur_iv = intervals[0]

            def _mark(active: bool, text: str) -> str:
                return f"{_C.wrap('●', BRIGHT_GREEN)} {text}" if active else f"  {text}"

            def _mark_toggle(active: bool, text: str) -> str:
                off_dot = _C.wrap("●", _C._code("\x1b[38;5;242m"))
                return f"{_C.wrap('●', BRIGHT_GREEN)} {text}" if active else f"{off_dot} {text}"

            items: List[Tuple[str, str, str]] = [
                ("toggle_chg", _mark_toggle(show_chg, "Show CHG"), "Show or hide absolute price change column"),
                ("toggle_chg_pct", _mark_toggle(show_pct, "Show CHG%"), "Show or hide percentage change column"),
            ]
            for iv in intervals:
                items.append(
                    (f"iv:{iv}", _mark(cur_iv == iv, iv), f"Calculate change from {iv} candle open")
                )
            items.append(("back", "Back", "Return"))

            sec_headers: Dict[str, str] = {"toggle_chg": "Columns"}
            sep_keys = ["toggle_chg_pct"]
            if intervals:
                sec_headers[f"iv:{intervals[0]}"] = "Timeframe"
                sep_keys.append(f"iv:{intervals[-1]}")

            choice = self._select_menu(
                "Home  ›  Settings  ›  General  ›  Watchlist Options",
                items,
                allow_back=True,
                initial_index=last,
                section_headers=sec_headers,
                separator_after_keys=sep_keys,
                boxed_sections=False,
                highlight_bg=False,
                subtitle="Choose visible change columns and reference timeframe",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)
            if choice == "toggle_chg":
                with self._state_lock:
                    self.state["watchlist_show_chg"] = not bool(self.state.get("watchlist_show_chg", True))
                    self._save()
            elif choice == "toggle_chg_pct":
                with self._state_lock:
                    self.state["watchlist_show_chg_pct"] = not bool(self.state.get("watchlist_show_chg_pct", True))
                    self._save()
            elif choice.startswith("iv:"):
                chosen_iv = choice.split(":", 1)[1]
                with self._state_lock:
                    self.state["watchlist_chg_interval"] = chosen_iv
                    self._save()
                return None

    def _submenu_storage_live(self) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            market = params["market"]
            symbols = params["symbols"]
            intervals = params["intervals"]
            stats = get_cache_stats(self.cache_dir, market=market, watchlist_symbols=symbols)
            orphans = stats["orphaned_symbols"]
            orphan_hint = (
                f"Remove {len(orphans)} removed coin(s): {', '.join(orphans[:5])}"
                + ("..." if len(orphans) > 5 else "")
                if orphans
                else "No orphaned coins in current market"
            )

            def _build_live_items() -> List[Tuple[str, str, str]]:
                with self._state_lock:
                    cur_limit = int(self.state.get("cache_limit", self.cache_limit))
                    if cur_limit <= 0:
                        cur_limit = 1000
                limit_val = _C.wrap(str(cur_limit), BRIGHT_CYAN, BOLD)
                return [
                    ("cache_limit", f"RAM Candle Limit: {limit_val}", "Max live candles kept in RAM per timeframe (1 - 10,000)"),
                    ("clean_orphans", f"Clean Orphaned Cache ({len(orphans)})", orphan_hint),
                    ("repair_gaps", "Check & Repair Active Gaps", "Scan active period chunk for missing intervals and heal via REST"),
                    ("back", "Back", "Return to Settings"),
                ]

            info_lines = [
                f"  {BRIGHT_CYAN}{BOLD}┌─ Live & RAM {'─' * 53}{RESET}",
                f"    {DIM}Active Size:{RESET} {WHITE}{format_bytes(stats.get('active_bytes', stats.get('live_bytes', 0)))}{RESET}  {DIM}•{RESET}  "
                f"{DIM}Orphans:{RESET} {YELLOW if orphans else DIM}{len(orphans)} symbol(s) ({format_bytes(stats['orphaned_bytes'])}){RESET}",
                f"  {DIM}└{'─' * 68}{RESET}",
            ]
            items = _build_live_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  General  ›  Live & RAM",
                _build_live_items,
                allow_back=True,
                initial_index=last,
                info_builder=lambda: info_lines,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "cache_limit":
                res = self._submenu_cache_limit()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "clean_orphans":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Storage  ›  Live Data  ›  Clean Orphans")
                if not orphans:
                    print(f"\n  {GREEN}No orphaned cache directories found for {market}.{RESET}")
                    _pause()
                    continue
                print(f"\n  {YELLOW}Orphaned symbols in {market}:{RESET} {', '.join(orphans)}")
                print(f"  {DIM}Files: {stats['orphaned_files']}  •  Size: {format_bytes(stats['orphaned_bytes'])}{RESET}")
                try:
                    confirm = input(f"\n  {BRIGHT_CYAN}Delete these cached files? (y/N):{RESET} ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    confirm = "n"
                if confirm in ("y", "yes"):
                    res = cleanup_orphaned_cache(self.cache_dir, market=market, keep_symbols=symbols)
                    print(
                        f"\n  {GREEN}Cleaned {res['removed_symbols']} symbol(s), "
                        f"{res['removed_files']} file(s), freed {format_bytes(res['freed_bytes'])}.{RESET}"
                    )
                    _pause()
            elif choice == "repair_gaps":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Storage  ›  Live Data  ›  Repair Gaps")
                if not symbols:
                    print(f"\n  {YELLOW}Watchlist is empty.{RESET}")
                    _pause()
                    continue
                print(f"\n  {DIM}Scanning {len(symbols)} symbol(s) across {len(intervals)} timeframe(s)...{RESET}")
                res = repair_watchlist_gaps(
                    symbols=symbols,
                    intervals=intervals,
                    market=market,
                    cache_dir=self.cache_dir,
                    cache_limit=params["cache_limit"],
                    timeout=self.timeout,
                    proxy=self.proxy,
                )
                print(f"  {DIM}Scanned files  :{RESET} {res['scanned_files']}")
                print(f"  {DIM}Time gaps      :{RESET} {res['gaps_found']}")
                print(f"  {DIM}Price anomalies:{RESET} {res.get('anomalies_found', 0)}")
                print(f"  {DIM}Files repaired :{RESET} {res['repaired_files']}")
                print(f"  {DIM}Candles healed :{RESET} {BRIGHT_GREEN}{res['healed_candles']}{RESET}")
                _pause()

    def _submenu_storage_historical(self) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            market = params["market"]
            symbols = params["symbols"]
            intervals = params["intervals"]
            stats = get_cache_stats(self.cache_dir, market=market, watchlist_symbols=symbols)
            orphans = stats["orphaned_symbols"]
            orphan_hint = (
                f"Remove {len(orphans)} removed coin(s): {', '.join(orphans[:5])}"
                + ("..." if len(orphans) > 5 else "")
                if orphans
                else "No orphaned coins in current market"
            )

            def _build_hist_items() -> List[Tuple[str, str, str]]:
                with self._state_lock:
                    cur_limit = int(self.state.get("cache_limit", self.cache_limit))
                    if cur_limit <= 0:
                        cur_limit = 1000
                    use_archive = bool(self.state.get("use_archive_downloads", True))
                    compress_hist = bool(self.state.get("compress_history", True))
                limit_val = _C.wrap(str(cur_limit), BRIGHT_CYAN, BOLD)
                archive_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if use_archive else _C.wrap("OFF", YELLOW)
                compress_val = _C.wrap("ON (.gz)", BRIGHT_GREEN, BOLD) if compress_hist else _C.wrap("OFF (.json)", YELLOW)
                if "BTCUSDT" in symbols:
                    ratio_label = f"{self._status_dot(bool(params['cache_ratio']))} Cache BTC Pair (RAM)"
                    ratio_hint = "Cache COIN/BTC ratio candles in RAM (auto-updated on WS ticks)"
                else:
                    ratio_label = f"{self._status_dot(False)} Cache BTC Pair (RAM)"
                    ratio_hint = "Requires BTCUSDT in watchlist"
                inv = get_historical_inventory(self.cache_dir, market=market)
                return [
                    ("inventory", f"History Inventory ({len(inv)} coins) {DIM}›{RESET}", "View cached coins, timeframes, chunks, and disk sizes"),
                    ("use_archive", f"{self._status_dot(use_archive)} Archive Fast-Path", "Use data.binance.vision monthly ZIPs (0 API weight) with REST fallback"),
                    ("compress_history", f"{self._status_dot(compress_hist)} Compress History (.gz)", "Gzip-compress closed historical chunks (~80% smaller on disk)"),
                    ("backfill_all", f"Backfill All Watchlist {DIM}›{RESET}", f"Fetch deep historical candles for all {len(symbols)} coin(s)"),
                    ("prune_history", f"Prune Old Chunks {DIM}›{RESET}", "Delete historical chunks older than 30d / 90d / 1y"),
                    ("cache_limit", f"RAM Candle Limit: {limit_val} {DIM}›{RESET}", "Max live candles kept in RAM per timeframe (1 - 10,000)"),
                    ("ratio", ratio_label, ratio_hint),
                    ("clean_orphans", f"Clean Orphans ({len(orphans)})", orphan_hint),
                    ("repair_gaps", "Repair Active Gaps", "Check active chunk for time gaps & price anomalies via REST"),
                    ("back", "Back", "Return to Settings"),
                ]

            info_lines = [
                f"  {DIM}│{RESET} {DIM}Disk:{RESET} {BRIGHT_CYAN}Total {format_bytes(stats.get('market_bytes', 0))}{RESET}  {DIM}•{RESET}  "
                f"{WHITE}Active {format_bytes(stats.get('active_bytes', 0))}{RESET}  {DIM}•{RESET}  "
                f"{DIM}Archived{RESET} {BRIGHT_CYAN}{format_bytes(stats.get('archive_bytes', 0))}{RESET} {DIM}({stats.get('chunk_files', 0)} .gz){RESET}",
            ]
            items = _build_hist_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  Cache & History",
                _build_hist_items,
                allow_back=True,
                initial_index=last,
                info_builder=lambda: info_lines,
                use_ui_refresh=True,
                section_headers={"inventory": "Historical Archive", "cache_limit": "RAM & Maintenance"},
                separator_after_keys=["prune_history", "repair_gaps"],
                boxed_sections=False,
                subtitle="Manage historical chunks, RAM cache limit, and gap repair",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "cache_limit":
                res = self._submenu_cache_limit()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "ratio":
                if "BTCUSDT" not in symbols:
                    _clear_screen()
                    self._render_monitor_header("Home  ›  Settings  ›  Cache & History  ›  Cache BTC Pair")
                    print(f"\n  {YELLOW}BTCUSDT is not in your watchlist.{RESET}")
                    print(f"  {DIM}Cache BTC Pair stays OFF until BTCUSDT is added to the watchlist.{RESET}")
                    _pause()
                else:
                    with self._state_lock:
                        self.state["cache_ratio"] = not self.state.get("cache_ratio", True)
                        self._save()
            elif choice == "inventory":
                res = self._submenu_historical_inventory(market)
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "use_archive":
                with self._state_lock:
                    self.state["use_archive_downloads"] = not bool(self.state.get("use_archive_downloads", True))
                    self._save()
            elif choice == "compress_history":
                with self._state_lock:
                    self.state["compress_history"] = not bool(self.state.get("compress_history", True))
                    self._save()
            elif choice == "repair_gaps":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Cache & History  ›  Repair Gaps")
                if not symbols:
                    print(f"\n  {YELLOW}Watchlist is empty.{RESET}")
                    _pause()
                    continue
                print(f"\n  {DIM}Scanning {len(symbols)} symbol(s) across {len(intervals)} timeframe(s)...{RESET}")
                res = repair_watchlist_gaps(
                    symbols=symbols,
                    intervals=intervals,
                    market=market,
                    cache_dir=self.cache_dir,
                    cache_limit=params["cache_limit"],
                    timeout=self.timeout,
                    proxy=self.proxy,
                )
                print(f"  {DIM}Scanned files  :{RESET} {res['scanned_files']}")
                print(f"  {DIM}Time gaps      :{RESET} {res['gaps_found']}")
                print(f"  {DIM}Price anomalies:{RESET} {res.get('anomalies_found', 0)}")
                print(f"  {DIM}Files repaired :{RESET} {res['repaired_files']}")
                print(f"  {DIM}Candles healed :{RESET} {BRIGHT_GREEN}{res['healed_candles']}{RESET}")
                _pause()
            elif choice == "clean_orphans":
                _clear_screen()
                self._render_monitor_header("Home  ›  Settings  ›  Cache & History  ›  Clean Orphans")
                if not orphans:
                    print(f"\n  {GREEN}No orphaned cache directories found for {market}.{RESET}")
                    _pause()
                    continue
                print(f"\n  {YELLOW}Orphaned symbols in {market}:{RESET} {', '.join(orphans)}")
                print(f"  {DIM}Files: {stats['orphaned_files']}  •  Size: {format_bytes(stats['orphaned_bytes'])}{RESET}")
                try:
                    confirm = input(f"\n  {BRIGHT_CYAN}Delete these cached files? (y/N):{RESET} ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    confirm = "n"
                if confirm in ("y", "yes"):
                    res = cleanup_orphaned_cache(self.cache_dir, market=market, keep_symbols=symbols)
                    print(
                        f"\n  {GREEN}Cleaned {res['removed_symbols']} symbol(s), "
                        f"{res['removed_files']} file(s), freed {format_bytes(res['freed_bytes'])}.{RESET}"
                    )
                    _pause()
            elif choice == "backfill_all":
                if not symbols:
                    _clear_screen()
                    self._render_monitor_header("Home  ›  Settings  ›  Storage  ›  Historical Data  ›  Backfill")
                    print(f"\n  {YELLOW}Watchlist is empty.{RESET}")
                    _pause()
                    continue
                depth_choice = self._select_menu(
                    "Home  ›  Settings  ›  Storage  ›  Historical Data  ›  Range",
                    [
                        ("30d", "Last 30 Days", "Fast backfill of recent 1 month"),
                        ("6m", "Last 6 Months", "Medium backfill"),
                        ("1y", "Last 1 Year", "1 year of historical candles"),
                        ("3y", "Last 3 Years", "Deep multi-year backfill"),
                        ("max", "All Available (since 2017)", "Full exchange history"),
                        ("back", "Back", ""),
                    ],
                    allow_back=True,
                )
                if depth_choice == "__EXIT__":
                    return "__EXIT__"
                if depth_choice and depth_choice != "back":
                    target_ms = resolve_history_target_ms(depth_choice)
                    if target_ms is not None:
                        _clear_screen()
                        self._render_monitor_header(f"Home  ›  Settings  ›  Storage  ›  Backfill ({depth_choice})")
                        print(f"\n  {DIM}Backfilling {len(symbols)} symbol(s) × {len(intervals)} timeframe(s)... Press Ctrl+C to pause/stop.{RESET}\n")
                        try:
                            for sym in symbols:
                                for iv in intervals:
                                    self._backfill_status = f"{sym} {iv}"
                                    print(f"  {BRIGHT_CYAN}→ {sym} {iv}{RESET}", end=" ", flush=True)
                                    prog = backfill_symbol_history(
                                        symbol=sym,
                                        interval=iv,
                                        market=market,
                                        target_start_ms=target_ms,
                                        cache_dir=self.cache_dir,
                                        use_archive=params["use_archive_downloads"],
                                        compress=params["compress_history"],
                                        timeout=self.timeout,
                                        proxy=self.proxy,
                                    )
                                    if prog.error:
                                        print(f"{RED}[ERROR: {prog.error}]{RESET}")
                                    else:
                                        earliest_str = utc_iso_to_local(None) if prog.earliest_ts is None else time.strftime("%Y-%m-%d", time.gmtime(prog.earliest_ts / 1000))
                                        print(f"{BRIGHT_GREEN}+{prog.fetched_candles} candles{RESET} {DIM}(earliest: {earliest_str}){RESET}")
                        except KeyboardInterrupt:
                            print(f"\n  {YELLOW}Backfill paused. Progress saved to manifest.json — re-run anytime to resume.{RESET}")
                        finally:
                            self._backfill_status = None
                        _pause()
            elif choice == "prune_history":
                prune_choice = self._select_menu(
                    "Home  ›  Settings  ›  Storage  ›  Historical Data  ›  Prune",
                    [
                        ("30d", "Keep Last 30 Days", "Delete historical chunks older than 30 days"),
                        ("90d", "Keep Last 90 Days", "Delete historical chunks older than 90 days"),
                        ("1y", "Keep Last 1 Year", "Delete historical chunks older than 1 year"),
                        ("back", "Back", ""),
                    ],
                    allow_back=True,
                )
                if prune_choice == "__EXIT__":
                    return "__EXIT__"
                if prune_choice and prune_choice != "back":
                    cutoff = resolve_history_target_ms(prune_choice)
                    if cutoff is not None:
                        res = prune_history_before(self.cache_dir, market=market, cutoff_ts=cutoff)
                        _clear_screen()
                        self._render_monitor_header("Home  ›  Settings  ›  Storage  ›  Historical Data  ›  Prune")
                        print(
                            f"\n  {GREEN}Removed {res['removed_chunks']} chunk(s), "
                            f"freed {format_bytes(res['freed_bytes'])}.{RESET}"
                        )
                        _pause()

    def _submenu_historical_inventory(self, market: str) -> Optional[str]:
        idx = 0
        last_term_size: Optional[Tuple[int, int]] = None
        scroll_y = 0
        follow_focus = False
        crumb = "Home  ›  Settings  ›  Cache & History  ›  History Inventory"
        while True:
            inv = get_historical_inventory(self.cache_dir, market=market)
            if not inv:
                _clear_screen()
                self._render_monitor_header(crumb)
                print(f"\n  {WHITE}{BOLD}History Inventory{RESET}")
                print(f"  {DIM}Inspect cached symbols, timeframes, chunks, and disk usage{RESET}")
                print(f"\n  {YELLOW}No historical chunks found.{RESET}")
                print(f"  {DIM}Use Watchlist → Coin → Backfill History or Backfill All Watchlist History to download old data.{RESET}")
                _pause()
                return None

            idx = max(0, min(idx, len(inv) - 1))
            inner_w = self._box_inner_width()
            content_w = 4 + 12 + 6 + 8 + 10
            n_gaps = 3
            total_gap = max(n_gaps * 2, inner_w - content_w - 4)
            base_g, rem_g = divmod(total_gap, n_gaps)
            g1, g2, g3 = [" " * (base_g + (1 if j < rem_g else 0)) for j in range(n_gaps)]
            table_w = max(inner_w, content_w + 4 + total_gap)
            eol = "\x1b[K" if sys.stdout.isatty() else ""

            hdr_buf = io.StringIO()
            with contextlib.redirect_stdout(hdr_buf):
                self._render_monitor_header(crumb)
                print(eol)
                print(f"  {WHITE}{BOLD}History Inventory{RESET}{eol}")
                print(f"  {DIM}Inspect cached symbols, timeframes, chunks, and disk usage{RESET}{eol}")
                print(eol)
                print(f"    {BOLD}{'#':<3} {'SYMBOL':<12}{g1}{'TFs':>6}{g2}{'CHUNKS':>8}{g3}{'SIZE':>10}{RESET}{eol}")
                print(f"  {DIM}{'─' * table_w}{RESET}{eol}")
            header_lines = hdr_buf.getvalue().splitlines()

            total_chunks = sum(int(e.get("chunks_count", 0)) for e in inv)
            total_bytes = sum(int(e.get("archive_bytes", 0)) for e in inv)
            nav_hint = self._format_key_hints(
                ("↑/↓", "Move"),
                ("Enter", "Select"),
                ("1-9", "Quick Pick"),
                ("Esc/←", "Back"),
            )
            footer_lines = [
                f"  {DIM}{'─' * table_w}{RESET}{eol}",
                f"    {BOLD}{'Total':<16}{g1}{'':>6}{g2}{WHITE}{total_chunks:>8}{RESET}{g3}{WHITE}{BOLD}{format_bytes(total_bytes):>10}{RESET}{eol}",
                eol,
                f"  {nav_hint}{eol}",
            ]

            _, term_rows = self._term_size()
            row_lines: List[str] = []
            for i, entry in enumerate(inv):
                sym = entry["symbol"]
                tf_cnt = len(entry.get("timeframes") or [])
                chunks_cnt = int(entry.get("chunks_count", 0))
                arch_bytes = int(entry.get("archive_bytes", 0))
                num = i + 1
                size_str = format_bytes(arch_bytes)
                if i == idx:
                    pfx = f"  {BRIGHT_CYAN}{BOLD}›{RESET} "
                    sym_txt = f"{BRIGHT_CYAN}{BOLD}{sym:<12}{RESET}"
                    num_txt = f"{WHITE}{num:<3}{RESET}"
                else:
                    pfx = "    "
                    sym_txt = f"{WHITE}{sym:<12}{RESET}"
                    num_txt = f"{DIM}{num:<3}{RESET}"
                row_lines.append(
                    f"{pfx}{num_txt} {sym_txt}{g1}{tf_cnt:>6}{g2}{chunks_cnt:>8}{g3}{size_str:>10}{eol}"
                )

            if follow_focus:
                scroll_y = self._ensure_line_visible(scroll_y, len(header_lines) + idx, term_rows)
                follow_focus = False

            last_term_size, scroll_y = self._write_live_frame(
                header_lines + row_lines + footer_lines,
                last_term_size,
                scroll_y=scroll_y,
            )

            try:
                key = _read_key()
            except (KeyboardInterrupt, EOFError):
                return None

            new_scroll = self._apply_scroll_key(key, scroll_y, term_rows)
            if new_scroll is not None:
                scroll_y = new_scroll
                continue

            chosen_sym: Optional[str] = None
            if key in ("UP", "k", "K"):
                idx = (idx - 1) % len(inv)
                follow_focus = True
                continue
            if key in ("DOWN", "j", "J"):
                idx = (idx + 1) % len(inv)
                follow_focus = True
                continue
            if key == "ENTER":
                chosen_sym = inv[idx]["symbol"]
            elif key in ("ESC", "LEFT", "BACKSPACE", "b", "B", "q", "Q"):
                return None
            elif key.isdigit() and key != "0":
                n = int(key) - 1
                if 0 <= n < len(inv):
                    idx = n
                    chosen_sym = inv[n]["symbol"]

            if chosen_sym is not None:
                res = self._submenu_coin_history(
                    chosen_sym,
                    breadcrumb_prefix=f"{crumb}  ›  {chosen_sym}",
                    back_label="Return to History Inventory",
                )
                if res == "__EXIT__":
                    return "__EXIT__"

    def _symbol_history_info_lines(
        self,
        sym: str,
        market: str,
        selected: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        if selected is None:
            inv = get_historical_inventory(self.cache_dir, market=market)
            selected = next((e for e in inv if e["symbol"] == sym), None)
        if not selected or not selected.get("timeframes"):
            return [f"  {DIM}No historical chunks cached for {sym} yet.{RESET}"]
        inner_w = self._box_inner_width()
        content_w = 6 + 11 + 11 + 10 + 8 + 10
        n_gaps = 5
        total_gap = max(n_gaps * 2, inner_w - content_w - 4)
        base_g, rem_g = divmod(total_gap, n_gaps)
        g1, g2, g3, g4, g5 = [
            " " * (base_g + (1 if idx_g < rem_g else 0)) for idx_g in range(n_gaps)
        ]
        table_w = max(inner_w, content_w + 4 + total_gap)
        lines = [
            f"    {BOLD}{'TF':<6}{g1}{'START (UTC)':<11}{g2}{'END (UTC)':<11}{g3}{'CANDLES':>10}{g4}{'CHUNKS':>8}{g5}{'SIZE':>10}{RESET}",
            f"  {DIM}{'─' * table_w}{RESET}",
        ]
        for r in selected["timeframes"]:
            s_d = str(r.get("start_utc") or "-")[:10]
            e_d = str(r.get("end_utc") or "-")[:10]
            lines.append(
                f"    {BRIGHT_CYAN}{r['interval']:<6}{RESET}{g1}{s_d:<11}{g2}{e_d:<11}"
                f"{g3}{r['total_count']:>10,}{g4}{r['chunks_count']:>8}{g5}{format_bytes(r['archive_bytes']):>10}"
            )
        lines.append(f"  {DIM}{'─' * table_w}{RESET}")
        lines.append(
            f"    {BOLD}{'Total':<6}{g1}{'':<11}{g2}{'':<11}{g3}{'':>10}"
            f"{g4}{WHITE}{selected['chunks_count']:>8}{RESET}{g5}{WHITE}{BOLD}{format_bytes(selected['archive_bytes']):>10}{RESET}"
        )
        return lines

    def _submenu_settings_storage(self) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            market = params["market"]
            symbols = params["symbols"]
            stats = get_cache_stats(self.cache_dir, market=market, watchlist_symbols=symbols)
            orphans = stats["orphaned_symbols"]

            def _build_storage_root() -> List[Tuple[str, str, str]]:
                with self._state_lock:
                    cur_limit = int(self.state.get("cache_limit", self.cache_limit))
                    if cur_limit <= 0:
                        cur_limit = 1000
                    use_archive = bool(self.state.get("use_archive_downloads", True))
                    compress_hist = bool(self.state.get("compress_history", True))
                live_sz = format_bytes(stats.get("active_bytes", stats.get("live_bytes", 0)))
                hist_sz = format_bytes(stats.get("archive_bytes", 0))
                return [
                    ("live_data", f"Live & RAM      ({live_sz})", f"RAM limit ({cur_limit}) • Clean orphans ({len(orphans)}), repair active gaps"),
                    ("historical_data", f"Historical Data ({hist_sz})", f"Archive ({'ON' if use_archive else 'OFF'}) • Compress ({'ON' if compress_hist else 'OFF'}) • Backfill & prune"),
                    ("back", "Back", "Return to Settings"),
                ]

            info_lines = [
                f"  {BRIGHT_CYAN}{BOLD}┌─ Storage ({self.cache_dir}) {'─' * 40}{RESET}",
                f"    {DIM}Total  :{RESET} {WHITE}{stats['total_files']} files{RESET}  {DIM}•{RESET}  {BRIGHT_CYAN}{format_bytes(stats['total_bytes'])}{RESET}",
                f"    {DIM}{market.capitalize():<7}:{RESET} {WHITE}{stats['market_files']} files{RESET}  {DIM}•{RESET}  {BRIGHT_CYAN}{format_bytes(stats['market_bytes'])}{RESET}",
                f"    {DIM}Split  :{RESET} {DIM}Active{RESET} {WHITE}{format_bytes(stats.get('active_bytes', stats.get('live_bytes', 0)))}{RESET}  {DIM}•{RESET}  {DIM}Archived{RESET} {BRIGHT_CYAN}{format_bytes(stats.get('archive_bytes', 0))}{RESET} {DIM}({stats.get('chunk_files', 0)} chunks){RESET}",
                f"    {DIM}Orphans:{RESET} {YELLOW if orphans else DIM}{len(orphans)} symbol(s) ({format_bytes(stats['orphaned_bytes'])}){RESET}",
                f"  {DIM}└{'─' * 68}{RESET}",
            ]
            items = _build_storage_root()
            choice = self._select_menu(
                "Home  ›  Settings  ›  Storage",
                _build_storage_root,
                allow_back=True,
                initial_index=last,
                info_builder=lambda: info_lines,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            res: Optional[str] = None
            if choice == "live_data":
                res = self._submenu_storage_live()
            elif choice == "historical_data":
                res = self._submenu_storage_historical()
            if res == "__EXIT__":
                return "__EXIT__"

    def _submenu_settings(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_settings_root_items()
            choice = self._select_menu(
                "Home  ›  Settings",
                self._build_settings_root_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
                section_headers={"connection": "Network & Services", "historical": "Data & Interface"},
                separator_after_keys=["macro_sync", "general"],
                boxed_sections=False,
                subtitle="Configure connections, local servers, cache, and UI",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            res: Optional[str] = None
            if choice == "connection":
                res = self._submenu_settings_connection()
            elif choice == "local_api":
                res = self._submenu_settings_local_api()
            elif choice == "mcp_server":
                res = self._submenu_settings_mcp()
            elif choice == "macro_sync":
                with self._state_lock:
                    self.state["macro_sync"] = not bool(self.state.get("macro_sync", True))
                    self._save()
            elif choice == "historical":
                res = self._submenu_storage_historical()
            elif choice == "general":
                res = self._submenu_settings_general()
            if res == "__EXIT__":
                return "__EXIT__"
