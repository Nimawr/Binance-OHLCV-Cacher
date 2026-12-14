"""Status box and Settings submenus (Connection, Local API, MCP Server, General)."""

from __future__ import annotations

import argparse
import time
from typing import Any, List, Optional, Tuple

from core.cache import (
    cleanup_orphaned_cache,
    format_bytes,
    get_cache_stats,
    repair_watchlist_gaps,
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
)


class _SettingsMixin:
    """Status rendering and Settings menus for _InteractiveShell."""

    def _bg_status_lines(self, refresh_config: Optional[Tuple[str, float]] = None) -> List[str]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        if d_status["running"] and d_live and isinstance(d_live.get("ws"), dict):
            st = d_live["ws"]
        else:
            st = self.bg.status_dict()
        params = self._sync_params()
        state_txt = (
            _C.wrap("WS LIVE", BRIGHT_GREEN, BOLD)
            if (st.get("running") and st.get("connected"))
            else (_C.wrap("CONNECTING", BRIGHT_YELLOW, BOLD) if st.get("running") else _C.wrap("STOPPED", YELLOW))
        )
        sync_full = utc_iso_to_local(st.get("last_sync_utc"))
        sync_short = sync_full[11:] if len(sync_full) >= 19 else sync_full

        mkt = params["market"]
        mkt_txt = _C.wrap(mkt.upper(), BRIGHT_GREEN if mkt == "futures" else BRIGHT_CYAN, BOLD)
        tf_txt = _C.wrap(",".join(params["intervals"]), YELLOW)
        coins_txt = _C.wrap(str(len(params["symbols"])), BRIGHT_CYAN, BOLD)
        has_btc = "BTCUSDT" in params["symbols"]
        if params["cache_ratio"]:
            ratio_txt = _C.wrap("ON", BRIGHT_GREEN, BOLD)
        elif not has_btc:
            ratio_txt = _C.wrap("OFF (no BTC)", DIM)
        else:
            ratio_txt = _C.wrap("OFF", RED)

        rf_mode, rf_sec = refresh_config or self._ui_refresh_config()
        if rf_mode == "ws":
            rf_txt = _C.wrap("WS", BRIGHT_GREEN, BOLD)
        elif rf_mode == "manual":
            rf_txt = _C.wrap("Manual", YELLOW)
        else:
            rf_txt = _C.wrap(f"{rf_sec:g}s", BRIGHT_CYAN, BOLD)

        if d_status["running"] and d_live and d_live.get("uptime_sec") is not None:
            cli_uptime = _format_duration(float(d_live["uptime_sec"]))
        else:
            cli_uptime = _format_duration(time.monotonic() - self._started_at)
        ws_uptime = _format_duration(st.get("ws_uptime_sec"))

        api_port = int(params.get("api_port", 8080))
        if d_status["running"] and d_live is not None:
            api_is_on = bool(d_live.get("api_running", False))
            shown_port = int(d_live.get("api_port", api_port))
        else:
            api_is_on = self.api_server.running
            shown_port = self.api_server.port if api_is_on else api_port

        api_txt = _C.wrap(f"ON :{shown_port}", BRIGHT_GREEN, BOLD) if api_is_on else _C.wrap(f"OFF (:{shown_port})", RED)

        mcp_port = int(params.get("mcp_port", DEFAULT_MCP_PORT))
        if d_status["running"] and d_live is not None:
            mcp_is_on = bool(d_live.get("mcp_running", False))
            shown_mcp_port = int(d_live.get("mcp_port", mcp_port))
        else:
            mcp_is_on = self.mcp_server.running
            shown_mcp_port = self.mcp_server.port if mcp_is_on else mcp_port
        mcp_txt = (
            _C.wrap(f"ON :{shown_mcp_port}", BRIGHT_GREEN, BOLD)
            if mcp_is_on
            else _C.wrap(f"OFF (:{shown_mcp_port})", RED)
        )

        daemon_mode = bool(self.state.get("daemon_mode", False))
        if daemon_mode and d_status["running"]:
            daemon_txt = _C.wrap(f"ON (PID {d_status['pid']})", BRIGHT_GREEN, BOLD)
        elif daemon_mode:
            daemon_txt = _C.wrap("ON", BRIGHT_GREEN, BOLD)
        else:
            daemon_txt = _C.wrap("OFF", DIM)

        conn_line = (
            f"    {DIM}Conn  :{RESET} {state_txt} {DIM}({ws_uptime}){RESET} {DIM}•{RESET} "
            f"{DIM}Msgs:{RESET} {BRIGHT_CYAN}{st.get('messages', 0)}{RESET} {DIM}•{RESET} "
            f"{DIM}Flushes:{RESET} {BRIGHT_CYAN}{st['cycles']}{RESET} {DIM}•{RESET} "
            f"{DIM}Sync:{RESET} {WHITE}{sync_short}{RESET}"
        )
        server_line = (
            f"    {DIM}Server:{RESET} {DIM}API:{RESET} {api_txt} {DIM}•{RESET} "
            f"{DIM}MCP:{RESET} {mcp_txt} {DIM}•{RESET} "
            f"{DIM}Daemon:{RESET} {daemon_txt}"
        )
        cfg_line = (
            f"    {DIM}Config:{RESET} {mkt_txt} {DIM}•{RESET} "
            f"{tf_txt} {DIM}•{RESET} "
            f"{coins_txt} {DIM}coins{RESET} {DIM}•{RESET} "
            f"{DIM}BTC Pair:{RESET} {ratio_txt} {DIM}•{RESET} "
            f"{DIM}Refresh:{RESET} {rf_txt}"
        )
        if self.proxy:
            cfg_line += f" {DIM}•{RESET} {DIM}Proxy:{RESET} {BRIGHT_CYAN}{self.proxy}{RESET}"
        else:
            sys_proxy = get_system_http_proxy()
            if sys_proxy:
                cfg_line += f" {DIM}•{RESET} {DIM}Proxy:{RESET} {DIM}{sys_proxy} (sys){RESET}"

        border_w = self._box_inner_width() + 4
        sec_title = "Status"
        header_plain = f"{sec_title} • Uptime {cli_uptime}"
        bar = "─" * max(2, border_w - 5 - len(header_plain))
        lines = [
            (
                f"  {BRIGHT_CYAN}{BOLD}┌─ {sec_title}{RESET} "
                f"{DIM}•{RESET} {DIM}Uptime{RESET} {WHITE}{cli_uptime}{RESET} "
                f"{BRIGHT_CYAN}{BOLD}{bar}{RESET}"
            ),
            conn_line,
            server_line,
            cfg_line,
        ]
        if st.get("last_error"):
            err_msg = str(st["last_error"])
            max_err = max(40, border_w - 14)
            if len(err_msg) > max_err:
                err_msg = err_msg[: max_err - 3] + "..."
            lines.append(f"    {BRIGHT_RED}Error :{RESET} {RED}{err_msg}{RESET}")
        lines.append(f"  {DIM}└{'─' * (border_w - 2)}{RESET}")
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
                self._render_status_header("Home  ›  Settings  ›  Screen Refresh  ›  Custom Timer")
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
        lim_txt = "Unlimited" if cur_limit <= 0 else str(cur_limit)

        return [
            ("connection", f"Connection  ({ws_txt})", f"{params['market']} • {','.join(params['intervals'])} • WebSocket, proxy"),
            ("local_api", f"Local API   ({api_txt})", "Start/stop local REST API server & configure port"),
            ("mcp_server", f"MCP Server  ({mcp_txt})", "Start/stop local MCP HTTP server & configure port"),
            ("general", "General", f"Refresh ({rf_txt}) • Limit ({lim_txt}) • Cache storage, BTC pair, status"),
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
        params = self._sync_params()
        auto_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if auto_start else _C.wrap("OFF", RED)
        mkt = params["market"]
        mkt_val = _C.wrap(mkt, BRIGHT_GREEN if mkt == "futures" else BRIGHT_CYAN, BOLD)
        tf_val = _C.wrap(",".join(params["intervals"]), YELLOW)
        if self.proxy:
            proxy_val = _C.wrap(self.proxy, BRIGHT_CYAN)
        else:
            sys_proxy = get_system_http_proxy()
            proxy_val = _C.wrap(f"Auto ({sys_proxy})", DIM) if sys_proxy else _C.wrap("(none)", DIM)
        return [
            ("bg_toggle", bg_label, bg_hint),
            ("auto_start", f"Auto-Start on Launch: {auto_val}", "Start WebSocket sync automatically when CLI opens"),
            ("market", f"Market: {mkt_val}", "Switch between futures and spot"),
            ("intervals", f"Timeframes: {tf_val}", "Edit tracked timeframes"),
            ("proxy", f"HTTP Proxy: {proxy_val}", "Set or clear HTTP/HTTPS proxy"),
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
            ("toggle", f"{label}: {state_val}", hint),
            ("port", f"{label} Port: {_C.wrap(str(port), BRIGHT_CYAN, BOLD)}", f"Change {label} port (1-65535)"),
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
                self._render_status_header(f"{breadcrumb}  ›  Port")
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
            cur_limit = int(self.state.get("cache_limit", self.cache_limit))
        status_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if show_status else _C.wrap("OFF", RED)
        limit_text = "Unlimited" if cur_limit <= 0 else str(cur_limit)
        limit_val = _C.wrap(limit_text, BRIGHT_CYAN, BOLD)

        stats = get_cache_stats(self.cache_dir, market=mkt, watchlist_symbols=params["symbols"])
        storage_val = _C.wrap(f"{stats['total_files']} files ({format_bytes(stats['total_bytes'])})", BRIGHT_CYAN)
        orphans = stats["orphaned_symbols"]
        storage_hint = (
            f"{len(orphans)} orphaned coin(s) ({format_bytes(stats['orphaned_bytes'])}) — manage or repair gaps"
            if orphans
            else "View disk usage, clean removed coins, or repair cache gaps"
        )
        return [
            ("ui_refresh", f"Screen Refresh: {rf_val}", "Live on WS message, timer interval, or manual"),
            ("cache_limit", f"Candle Limit: {limit_val}", "Max candles cached per timeframe (300 / 500 / 1000 / Unlimited)"),
            ("cache_storage", f"Cache Storage: {storage_val}", storage_hint),
            ("ratio", ratio_label, ratio_hint),
            ("show_status", f"Show Status: {status_val}", "Show compact Status box across screens"),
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
                ("300", _mark(300, "300 candles (default)"), "Balanced speed and disk usage"),
                ("500", _mark(500, "500 candles"), "Extended short-term history"),
                ("1000", _mark(1000, "1000 candles"), "Deep history for indicators"),
                ("0", _mark(0, "Unlimited"), "Keep all streamed/synced candles (seeds 300 initially)"),
                ("custom", "Custom...", "Enter a custom positive integer (or 0 for Unlimited)"),
                ("back", "Back", ""),
            ],
            allow_back=True,
        )
        if choice == "__EXIT__":
            return "__EXIT__"
        if choice is None or choice == "back":
            return None

        new_limit: Optional[int] = None
        if choice in ("300", "500", "1000", "0"):
            new_limit = int(choice)
        elif choice == "custom":
            _clear_screen()
            self._render_status_header("Home  ›  Settings  ›  Candle Limit  ›  Custom")
            print(f"\n  {DIM}Current: {'Unlimited' if cur <= 0 else cur}{RESET}")
            try:
                raw = input(f"  {BRIGHT_CYAN}Max candles per timeframe (0 = Unlimited):{RESET} ").strip()
                if raw:
                    val = int(raw)
                    if val < 0:
                        raise ValueError("Limit must be 0 or a positive integer.")
                    new_limit = val
            except Exception as exc:
                print(f"  {RED}[ERROR] {exc}{RESET}")
                _pause()
                return None

        if new_limit is not None:
            with self._state_lock:
                self.cache_limit = new_limit
                self.state["cache_limit"] = new_limit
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
                f"    {DIM}Orphans:{RESET} {YELLOW if orphans else DIM}{len(orphans)} symbol(s) ({format_bytes(stats['orphaned_bytes'])}){RESET}",
                f"  {DIM}└{'─' * 68}{RESET}",
            ]
            choice = self._select_menu(
                "Home  ›  Settings  ›  Cache Storage",
                [
                    ("clean_orphans", f"Clean Orphaned Cache ({len(orphans)})", orphan_hint),
                    ("repair_gaps", "Check & Repair Cache Gaps", "Scan cached candles for missing intervals and backfill via REST"),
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
                self._render_status_header("Home  ›  Settings  ›  Clean Orphaned Cache")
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
                self._render_status_header("Home  ›  Settings  ›  Check & Repair Gaps")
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
                print(f"  {DIM}Scanned files :{RESET} {res['scanned_files']}")
                print(f"  {DIM}Gaps detected :{RESET} {res['gaps_found']}")
                print(f"  {DIM}Files repaired:{RESET} {res['repaired_files']}")
                print(f"  {DIM}Candles healed:{RESET} {BRIGHT_GREEN}{res['healed_candles']}{RESET}")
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
            elif choice == "market":
                m_choice = self._select_menu(
                    "Home  ›  Settings  ›  Connection  ›  Select Market",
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
                self._render_status_header("Home  ›  Settings  ›  Connection  ›  Timeframes")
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
            elif choice == "proxy":
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Connection  ›  HTTP Proxy")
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
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "ui_refresh":
                res = self._submenu_ui_refresh()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "cache_limit":
                res = self._submenu_cache_limit()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "cache_storage":
                res = self._submenu_cache_storage()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "ratio":
                params = self._sync_params()
                if "BTCUSDT" not in params["symbols"]:
                    _clear_screen()
                    self._render_status_header("Home  ›  Settings  ›  General  ›  Cache BTC Pair")
                    print(f"\n  {YELLOW}BTCUSDT is not in your watchlist.{RESET}")
                    print(f"  {DIM}Cache BTC Pair stays OFF until BTCUSDT is added to the watchlist.{RESET}")
                    _pause()
                else:
                    with self._state_lock:
                        self.state["cache_ratio"] = not self.state.get("cache_ratio", True)
                        self._save()
            elif choice == "show_status":
                with self._state_lock:
                    self.state["show_home_status"] = not bool(self.state.get("show_home_status", True))
                    self._save()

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
            elif choice == "general":
                res = self._submenu_settings_general()
            if res == "__EXIT__":
                return "__EXIT__"
