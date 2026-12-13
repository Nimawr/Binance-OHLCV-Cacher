"""Daemon PID, live status, and log inspection helpers."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from core.config import DEFAULT_CACHE_DIR

DAEMON_LOG_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB


def daemon_pid_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "daemon.pid"


def daemon_status_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "daemon_status.json"


def daemon_log_path(cache_dir: str = DEFAULT_CACHE_DIR) -> Path:
    return Path(cache_dir) / "daemon.log"


def rotate_daemon_log(
    cache_dir: str = DEFAULT_CACHE_DIR,
    max_bytes: int = DAEMON_LOG_MAX_BYTES,
    *,
    in_place: bool = False,
) -> bool:
    """Rotate daemon.log -> daemon.log.1 when size reaches max_bytes."""
    log_file = daemon_log_path(cache_dir)
    try:
        if not log_file.is_file() or log_file.stat().st_size < max_bytes:
            return False
    except OSError:
        return False
    backup = log_file.with_name(f"{log_file.name}.1")
    try:
        if in_place:
            sys.stdout.flush()
            sys.stderr.flush()
            shutil.copy2(log_file, backup)
            with open(log_file, "r+b") as fh:
                fh.truncate(0)
        else:
            os.replace(log_file, backup)
        return True
    except OSError:
        return False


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
        try:
            pid_file.unlink()
        except OSError:
            pass
    return info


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
