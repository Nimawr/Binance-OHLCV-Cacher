"""Headless WebSocket daemon runner and PID/log management."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.cache import _atomic_write_json, _load_interactive_state
from core.config import DEFAULT_CACHE_DIR, DEFAULT_CACHE_LIMIT, ms_to_iso
from .mcp.server import DEFAULT_MCP_PORT, _McpServerManager
from .server import _LocalApiServerManager
from network.websocket import _BackgroundSyncManager


def daemon_pid_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "daemon.pid"


def daemon_status_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "daemon_status.json"


def daemon_log_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "daemon.log"


def tui_pid_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "tui.pid"


def write_tui_pid(cache_dir: str = DEFAULT_CACHE_DIR) -> None:
    path = tui_pid_path(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()), encoding="utf-8")


def clear_tui_pid(cache_dir: str = DEFAULT_CACHE_DIR) -> None:
    path = tui_pid_path(cache_dir)
    try:
        if path.is_file() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


def read_daemon_live_status(cache_dir: str = DEFAULT_CACHE_DIR) -> Optional[Dict[str, Any]]:
    """Read live status snapshot written by the running background daemon."""
    path = daemon_status_path(cache_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, TypeError):
        return None


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def get_daemon_status(cache_dir: str = DEFAULT_CACHE_DIR) -> Dict[str, Any]:
    """Inspect daemon.pid and return current daemon status."""
    pid_file = daemon_pid_path(cache_dir)
    log_file = daemon_log_path(cache_dir)
    info: Dict[str, Any] = {
        "running": False,
        "pid": None,
        "started_at_utc": None,
        "market": None,
        "symbols": [],
        "log_path": str(log_file),
    }
    if not pid_file.is_file():
        return info
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        if raw.startswith("{"):
            data = json.loads(raw)
            pid = int(data.get("pid", 0))
            info["started_at_utc"] = data.get("started_at_utc")
            info["market"] = data.get("market")
            info["symbols"] = data.get("symbols", [])
        else:
            pid = int(raw)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return info

    if _is_pid_alive(pid):
        info["running"] = True
        info["pid"] = pid
    else:
        # Stale PID file
        try:
            pid_file.unlink()
        except OSError:
            pass
    return info


def run_daemon_foreground(args: argparse.Namespace, market_explicit: bool = False) -> int:
    """Run WebSocket & REST API background service headlessly until SIGINT or SIGTERM."""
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
            "cache_ratio": bool(st.get("cache_ratio", True)),
            "cache_dir": cache_dir,
            "cache_limit": int(st.get("cache_limit", getattr(args, "cache_limit", DEFAULT_CACHE_LIMIT))),
            "api_port": int(st.get("api_port", 8080)),
            "api_enabled": bool(st.get("api_enabled", False)),
            "mcp_port": int(st.get("mcp_port", DEFAULT_MCP_PORT)),
            "mcp_enabled": bool(st.get("mcp_enabled", False)),
            "ws_enabled": bool(st.get("ws_enabled", True)),
            "daemon_mode": bool(st.get("daemon_mode", False)),
            "timeout": int(getattr(args, "timeout", 15)),
            "proxy": getattr(args, "proxy", None),
        }

    stop_requested = False

    def _handle_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    bg = _BackgroundSyncManager(_get_params)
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
    last_err: Optional[str] = None
    try:
        while not stop_requested:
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
            _atomic_write_json(
                status_file,
                {
                    "pid": os.getpid(),
                    "uptime_sec": max(0.0, time.monotonic() - daemon_started_mono),
                    "updated_at_ms": int(time.time() * 1000),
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
            if snap["last_error"] and snap["last_error"] != last_err:
                last_err = snap["last_error"]
                print(f"[{ms_to_iso(int(time.time() * 1000))}] WARN: {last_err}", flush=True)
            if time.monotonic() - last_report >= 60.0:
                last_report = time.monotonic()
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


def start_daemon_background(args: argparse.Namespace, market_explicit: bool = False) -> int:
    """Spawn the headless daemon in a detached background process."""
    cache_dir = str(getattr(args, "cache_dir", DEFAULT_CACHE_DIR))
    status = get_daemon_status(cache_dir)
    if status["running"]:
        print(f"Daemon is already running (PID {status['pid']}).")
        return 0

    log_file = daemon_log_path(cache_dir)
    log_file.parent.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, "-m", "services.daemon", "--cache-dir", cache_dir]
    if market_explicit and getattr(args, "market", None):
        cmd.extend(["--market", str(args.market)])
    if getattr(args, "intervals", None):
        cmd.extend(["--intervals", str(args.intervals)])
    if getattr(args, "proxy", None):
        cmd.extend(["--proxy", str(args.proxy)])

    env = os.environ.copy()
    src_dir = str(Path(__file__).resolve().parent.parent)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        popen_kwargs["start_new_session"] = True

    with open(log_file, "a", encoding="utf-8") as log_fh:
        popen_kwargs["stdout"] = log_fh
        popen_kwargs["stderr"] = log_fh
        proc = subprocess.Popen(cmd, **popen_kwargs)

    time.sleep(0.5)
    new_status = get_daemon_status(cache_dir)
    if new_status["running"]:
        print(f"Daemon started in background (PID {new_status['pid']}).")
        print(f"Log file: {log_file}")
        return 0
    if proc.poll() is not None:
        print(f"Daemon failed to start (exit code {proc.returncode}). Check {log_file}", file=sys.stderr)
        return 1
    print(f"Daemon launched (PID {proc.pid}). Log file: {log_file}")
    return 0


def stop_daemon(cache_dir: str = DEFAULT_CACHE_DIR) -> int:
    """Stop a running background daemon via SIGTERM."""
    status = get_daemon_status(cache_dir)
    if not status["running"] or status["pid"] is None:
        print("Daemon is not running.")
        return 0

    pid = int(status["pid"])
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        print(f"Failed to send SIGTERM to PID {pid}: {exc}", file=sys.stderr)
        return 1

    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            print(f"Daemon stopped (PID {pid}).")
            return 0
        time.sleep(0.2)

    print(f"Daemon (PID {pid}) did not exit within timeout.", file=sys.stderr)
    return 1


def print_daemon_status(cache_dir: str = DEFAULT_CACHE_DIR) -> int:
    """Print human-readable daemon status."""
    status = get_daemon_status(cache_dir)
    if status["running"]:
        syms = ",".join(status.get("symbols") or []) or "-"
        print(f"Daemon: RUNNING (PID {status['pid']})")
        if status.get("started_at_utc"):
            print(f"Started: {status['started_at_utc']}")
        if status.get("market"):
            print(f"Market: {status['market']} | Symbols: {syms}")
        print(f"Log: {status['log_path']}")
    else:
        print("Daemon: STOPPED")
    return 0


def print_daemon_logs(cache_dir: str = DEFAULT_CACHE_DIR, lines: int = 30) -> int:
    """Print the last N lines of daemon.log."""
    log_file = daemon_log_path(cache_dir)
    if not log_file.is_file():
        print(f"No daemon log found at {log_file}")
        return 0
    content = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in content[-max(1, lines):]:
        print(line)
    return 0


if __name__ == "__main__":
    _p = argparse.ArgumentParser(add_help=False)
    _p.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    _p.add_argument("--market", default=None)
    _p.add_argument("--intervals", default=None)
    _p.add_argument("--proxy", default=None)
    _p.add_argument("--cache-limit", type=int, default=DEFAULT_CACHE_LIMIT)
    _p.add_argument("--timeout", type=int, default=15)
    _ns = _p.parse_args()
    _mkt_explicit = _ns.market is not None
    if _ns.market is None:
        _ns.market = "futures"
    raise SystemExit(run_daemon_foreground(_ns, market_explicit=_mkt_explicit))
