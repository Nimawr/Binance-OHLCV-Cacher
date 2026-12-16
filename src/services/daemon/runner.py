"""Headless foreground daemon supervisor loop."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.cache import _atomic_write_json, _load_interactive_state, get_current_rss_bytes
from core.config import DEFAULT_CACHE_DIR, DEFAULT_CACHE_LIMIT, ms_to_iso
from network.websocket import _BackgroundSyncManager
from services.api import _LocalApiServerManager
from services.mcp.server import DEFAULT_MCP_PORT, _McpServerManager
from .live import watchlist_port
from .state import (
    _is_pid_alive,
    daemon_pid_path,
    daemon_status_path,
    get_daemon_status,
    rotate_daemon_log,
    tui_pid_path,
)

_STATUS_WRITE_INTERVAL_SEC = 1.0


def run_daemon_foreground(args: argparse.Namespace, market_explicit: bool = False) -> int:
    """Run WebSocket, REST API, and MCP background services headlessly until SIGINT or SIGTERM."""
    cache_dir = str(getattr(args, "cache_dir", DEFAULT_CACHE_DIR))
    state = _load_interactive_state(cache_dir, args, market_explicit)

    pid_file = daemon_pid_path(cache_dir)
    existing = get_daemon_status(cache_dir)
    if existing["running"] and existing["pid"] != os.getpid():
        print(f"[daemon] Already running (PID {existing['pid']}).", file=sys.stderr)
        return 1

    _atomic_write_json(
        pid_file,
        {
            "pid": os.getpid(),
            "started_at_utc": ms_to_iso(int(time.time() * 1000)),
            "market": state["market"],
            "intervals": state["intervals"],
            "symbols": state["symbols"],
        },
    )

    wl_path = Path(cache_dir) / "state.json"
    state_cache: Dict[str, Any] = {"mtime": 0.0, "state": state}

    def _get_params() -> Dict[str, Any]:
        try:
            mtime = wl_path.stat().st_mtime if wl_path.is_file() else 0.0
            if mtime != state_cache["mtime"]:
                state_cache["state"] = _load_interactive_state(cache_dir, args, market_explicit)
                state_cache["mtime"] = mtime
        except Exception:
            pass
        st = state_cache["state"]
        return {
            "market": st["market"],
            "intervals": list(st["intervals"]),
            "symbols": list(st["symbols"]),
            "macro_symbols": list(st.get("macro_symbols") or []),
            "cache_ratio": bool(st.get("cache_ratio", True)),
            "cache_dir": cache_dir,
            "cache_limit": int(st.get("cache_limit", getattr(args, "cache_limit", DEFAULT_CACHE_LIMIT))),
            "api_port": int(st.get("api_port", 8080)),
            "api_enabled": bool(st.get("api_enabled", False)),
            "mcp_port": int(st.get("mcp_port", DEFAULT_MCP_PORT)),
            "mcp_enabled": bool(st.get("mcp_enabled", False)),
            "ws_enabled": bool(st.get("ws_enabled", True)),
            "macro_sync": bool(st.get("macro_sync", True)),
            "compress_history": bool(st.get("compress_history", True)),
            "daemon_mode": bool(st.get("daemon_mode", False)),
            "timeout": int(getattr(args, "timeout", 15)),
            "proxy": st.get("proxy"),
        }

    stop_requested = False

    def _handle_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    live_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    live_socket.setblocking(False)
    live_port = watchlist_port(cache_dir)

    def _publish_tick(market: str, symbol: str, interval: str, close: float, updated_at_ms: int) -> None:
        port = live_port
        if port is not None:
            payload = json.dumps(
                [f"{market}:{symbol}:{interval}", close, updated_at_ms, bg.messages],
                separators=(",", ":"),
            )
            try:
                live_socket.sendto(payload.encode(), ("127.0.0.1", port))
            except OSError:
                pass

    bg = _BackgroundSyncManager(_get_params, on_live_tick=_publish_tick)
    api_mgr = _LocalApiServerManager(_get_params, get_bg=lambda: bg)
    mcp_mgr = _McpServerManager(_get_params)
    params = _get_params()
    print(
        f"[{ms_to_iso(int(time.time() * 1000))}] Daemon started (PID {os.getpid()}) | "
        f"market={params['market']} | symbols={','.join(params['symbols'])} | "
        f"intervals={','.join(params['intervals'])}",
        flush=True,
    )
    if params["ws_enabled"] and params["symbols"]:
        bg.start()
    if params["api_enabled"]:
        api_mgr.start(port=params["api_port"])
    if params["mcp_enabled"]:
        mcp_mgr.start(port=params["mcp_port"])

    status_file = daemon_status_path(cache_dir)
    daemon_started_mono = time.monotonic()
    last_report = time.monotonic()
    last_status_write = 0.0
    last_status_sig: Optional[tuple] = None
    last_err: Optional[str] = None
    try:
        while not stop_requested:
            live_port = watchlist_port(cache_dir)
            cur_params = _get_params()
            if not cur_params.get("daemon_mode", False):
                t_pid_file = tui_pid_path(cache_dir)
                if t_pid_file.is_file():
                    try:
                        t_pid = int(t_pid_file.read_text(encoding="utf-8").strip())
                    except (OSError, ValueError):
                        t_pid = 0
                    if t_pid > 0 and not _is_pid_alive(t_pid):
                        print(
                            f"[{ms_to_iso(int(time.time() * 1000))}] "
                            f"TUI process {t_pid} exited with Daemon OFF; stopping.",
                            flush=True,
                        )
                        stop_requested = True
                        break

            want_ws = bool(cur_params.get("ws_enabled", True)) and bool(cur_params.get("symbols"))
            if want_ws and not bg.running:
                bg.start()
            elif not want_ws and bg.running:
                bg.stop()

            want_api = bool(cur_params.get("api_enabled", False))
            want_port = int(cur_params.get("api_port", 8080))
            if want_api and not api_mgr.running:
                api_mgr.start(port=want_port)
            elif not want_api and api_mgr.running:
                api_mgr.stop()
            elif want_api and api_mgr.running and api_mgr.port != want_port:
                api_mgr.restart(want_port)

            want_mcp = bool(cur_params.get("mcp_enabled", False))
            want_mcp_port = int(cur_params.get("mcp_port", DEFAULT_MCP_PORT))
            if want_mcp and not mcp_mgr.running:
                mcp_mgr.start(port=want_mcp_port)
            elif not want_mcp and mcp_mgr.running:
                mcp_mgr.stop()
            elif want_mcp and mcp_mgr.running and mcp_mgr.port != want_mcp_port:
                mcp_mgr.restart(want_mcp_port)

            snap = bg.status_dict()
            now_mono = time.monotonic()
            status_sig = (
                snap["running"],
                snap["connected"],
                snap["cycles"],
                snap["last_error"],
                tuple(snap.get("cache_repairs", ())),
                tuple(sorted((snap.get("cache_repair_errors") or {}).items())),
                api_mgr.running,
                api_mgr.port if api_mgr.running else want_port,
                api_mgr.last_error,
                mcp_mgr.running,
                mcp_mgr.port if mcp_mgr.running else want_mcp_port,
                mcp_mgr.last_error,
            )
            ram_bytes = get_current_rss_bytes()
            if status_sig != last_status_sig or (now_mono - last_status_write) >= _STATUS_WRITE_INTERVAL_SEC:
                _atomic_write_json(
                    status_file,
                    {
                        "pid": os.getpid(),
                        "uptime_sec": max(0.0, now_mono - daemon_started_mono),
                        "updated_at_ms": int(time.time() * 1000),
                        "ram_bytes": ram_bytes,
                        "ws": snap,
                        "api_running": api_mgr.running,
                        "api_port": api_mgr.port if api_mgr.running else want_port,
                        "api_error": api_mgr.last_error,
                        "mcp_running": mcp_mgr.running,
                        "mcp_port": mcp_mgr.port if mcp_mgr.running else want_mcp_port,
                        "mcp_error": mcp_mgr.last_error,
                        "live_ticks": bg.live_ticks_snapshot(),
                    },
                )
                last_status_sig = status_sig
                last_status_write = now_mono
            if snap["last_error"] and snap["last_error"] != last_err:
                last_err = snap["last_error"]
                print(f"[{ms_to_iso(int(time.time() * 1000))}] WARN: {last_err}", flush=True)
            if now_mono - last_report >= 60.0:
                last_report = now_mono
                rotate_daemon_log(cache_dir, in_place=True)
                state_lbl = "connected" if snap["connected"] else ("running" if snap["running"] else "stopped")
                print(
                    f"[{ms_to_iso(int(time.time() * 1000))}] status={state_lbl} "
                    f"msgs={snap['messages']} flushes={snap['cycles']}",
                    flush=True,
                )
            time.sleep(0.4)
    finally:
        print(f"[{ms_to_iso(int(time.time() * 1000))}] Stopping daemon and flushing cache...", flush=True)
        mcp_mgr.stop()
        api_mgr.stop()
        bg.stop()
        live_socket.close()
        for fpath in (pid_file, status_file):
            try:
                if fpath.is_file():
                    fpath.unlink()
            except OSError:
                pass
        t_pid_file = tui_pid_path(cache_dir)
        try:
            if t_pid_file.is_file():
                t_pid = int(t_pid_file.read_text(encoding="utf-8").strip())
                if not _is_pid_alive(t_pid):
                    t_pid_file.unlink()
        except (OSError, ValueError):
            pass
        print(f"[{ms_to_iso(int(time.time() * 1000))}] Daemon stopped.", flush=True)
    return 0
