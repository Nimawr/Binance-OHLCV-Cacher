"""Non-blocking cached system network status probe (online, public IP, country, ping)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

from .proxy import resolve_http_proxy

_IP_ENDPOINTS = (
    ("https://ipinfo.io/json", "ip", "country"),
    ("https://ipwho.is/", "ip", "country_code"),
)


def _build_opener(proxy_url: Optional[str]) -> urllib.request.OpenerDirector:
    handlers = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    return urllib.request.build_opener(*handlers)


def _fetch_public_ip(
    opener: urllib.request.OpenerDirector, timeout: float = 3.5
) -> Tuple[Optional[str], Optional[str]]:
    """Fetch (ip, country_code) using the configured opener."""
    for url, ip_key, cc_key in _IP_ENDPOINTS:
        req = urllib.request.Request(url, headers={"User-Agent": "binance-ohlcv-cacher/1.0", "Accept": "application/json"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(8192).decode("utf-8", errors="replace")
            data = json.loads(raw)
            if isinstance(data, dict):
                ip = str(data.get(ip_key) or "").strip() or None
                cc = str(data.get(cc_key) or "").strip().upper() or None
                if ip:
                    return ip, cc
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
            continue
    return None, None


class NetworkStatusMonitor:
    """Thread-safe background probe for internet connectivity, public IP, and latency."""

    def __init__(
        self,
        on_update: Optional[Callable[[], None]] = None,
    ) -> None:
        self._on_update = on_update
        self._lock = threading.Lock()
        self._refreshing = False
        self._last_proxy: Optional[str] = None
        self._last_ws_connected: Optional[bool] = None
        self._snapshot: Dict[str, Any] = {
            "online": None,
            "ip": None,
            "country": None,
            "checking": False,
            "updated_at": 0.0,
        }

    def get_snapshot(
        self, proxy: Optional[str] = None, ws_connected: Optional[bool] = None
    ) -> Dict[str, Any]:
        """Return the latest cached status and trigger a background refresh when stale."""
        active_proxy = resolve_http_proxy(proxy)
        should_refresh = False
        with self._lock:
            initial = float(self._snapshot["updated_at"]) == 0.0
            proxy_changed = not initial and active_proxy != self._last_proxy
            conn_changed = (
                ws_connected is not None
                and self._last_ws_connected is not None
                and ws_connected != self._last_ws_connected
            )
            if ws_connected is not None:
                self._last_ws_connected = ws_connected

            if proxy_changed or (conn_changed and ws_connected is False):
                self._snapshot["online"] = None
                self._snapshot["ip"] = None
                self._snapshot["country"] = None

            if (initial or proxy_changed or conn_changed) and not self._refreshing:
                self._refreshing = True
                self._snapshot["checking"] = True
                self._last_proxy = active_proxy
                should_refresh = True
            snap = dict(self._snapshot)

        if should_refresh:
            t = threading.Thread(
                target=self._run_probe,
                args=(active_proxy,),
                name="net-status-probe",
                daemon=True,
            )
            t.start()
        return snap

    def _run_probe(self, active_proxy: Optional[str]) -> None:
        opener = _build_opener(active_proxy)
        ip, country = _fetch_public_ip(opener, timeout=3.5)
        online = ip is not None

        with self._lock:
            self._snapshot = {
                "online": online,
                "ip": ip,
                "country": country,
                "checking": False,
                "updated_at": time.monotonic(),
            }
            self._refreshing = False

        if self._on_update is not None:
            try:
                self._on_update()
            except Exception:
                pass
