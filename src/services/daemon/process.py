"""Background process spawn and stop helpers for the daemon."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

from core.config import DEFAULT_CACHE_DIR
from .state import _is_pid_alive, daemon_log_path, get_daemon_status, rotate_daemon_log


def start_daemon_background(args: argparse.Namespace, market_explicit: bool = False) -> int:
    """Spawn the headless daemon in a detached background process."""
    cache_dir = str(getattr(args, "cache_dir", DEFAULT_CACHE_DIR))
    status = get_daemon_status(cache_dir)
    if status["running"]:
        print(f"Daemon is already running (PID {status['pid']}).")
        return 0

    log_file = daemon_log_path(cache_dir)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    rotate_daemon_log(cache_dir, in_place=False)

    cmd = [sys.executable, "-m", "services.daemon", "--cache-dir", cache_dir]
    if market_explicit and getattr(args, "market", None):
        cmd.extend(["--market", str(args.market)])
    if getattr(args, "intervals", None):
        cmd.extend(["--intervals", str(args.intervals)])
    if getattr(args, "proxy", None):
        cmd.extend(["--proxy", str(args.proxy)])

    env = os.environ.copy()
    src_dir = str(Path(__file__).resolve().parent.parent.parent)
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
