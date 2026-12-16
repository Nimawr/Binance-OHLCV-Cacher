"""Deliver daemon ticks to the terminal watchlist over loopback."""

from __future__ import annotations

import json
import socket
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

from core.cache import _atomic_write_json


def _listener_path(cache_dir: str) -> Path:
    return Path(cache_dir) / "watchlist_listener.json"


def watchlist_port(cache_dir: str) -> Optional[int]:
    try:
        port = json.loads(_listener_path(cache_dir).read_text(encoding="utf-8"))["port"]
        return port if type(port) is int and 0 < port <= 65535 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


@contextmanager
def watchlist_listener(cache_dir: str) -> Iterator[Optional[socket.socket]]:
    sock = None
    port = None
    try:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            sock.setblocking(False)
            port = sock.getsockname()[1]
            _atomic_write_json(_listener_path(cache_dir), {"port": port})
        except OSError:
            yield None
        else:
            yield sock
    finally:
        if sock is not None:
            sock.close()
        if port is not None and watchlist_port(cache_dir) == port:
            try:
                _listener_path(cache_dir).unlink(missing_ok=True)
            except OSError:
                pass


def read_watchlist_ticks(sock: socket.socket, ticks: Dict[str, Any]) -> Optional[int]:
    # Limit draining under load so the terminal can still draw and read keys.
    max_msgs: Optional[int] = None
    for _ in range(256):
        try:
            raw = sock.recv(1024)
        except OSError:
            break
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, list) or len(parsed) < 3:
                continue
            key, close, updated_at_ms = parsed[0], parsed[1], parsed[2]
            msgs = parsed[3] if len(parsed) >= 4 and type(parsed[3]) is int else None
            if not isinstance(key, str) or type(updated_at_ms) is not int or type(close) not in (int, float):
                continue
        except (ValueError, TypeError):
            continue
        if updated_at_ms >= ticks.get(key, {}).get("updated_at_ms", 0):
            ticks[key] = {"close": close, "updated_at_ms": updated_at_ms}
        if msgs is not None and (max_msgs is None or msgs > max_msgs):
            max_msgs = msgs
    return max_msgs
