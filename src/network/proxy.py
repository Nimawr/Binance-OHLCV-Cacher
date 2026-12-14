"""HTTP/HTTPS proxy URL normalization and system proxy resolution."""

from __future__ import annotations

import urllib.parse
import urllib.request
from typing import Optional


def normalize_proxy_url(proxy: Optional[str]) -> Optional[str]:
    """Normalize and validate an HTTP/HTTPS proxy URL.

    Accepts bare ``host:port`` (prepends ``http://``), ``http://...``, and
    ``https://...``. Returns ``None`` for empty/whitespace input.
    Raises ``ValueError`` for invalid URLs or unsupported schemes.
    """
    if proxy is None:
        return None
    raw = str(proxy).strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme.startswith("socks"):
        raise ValueError(
            f"Unsupported proxy scheme '{scheme}' in '{proxy}'. Use an HTTP/HTTPS proxy (e.g. http://127.0.0.1:12334)."
        )
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported proxy scheme '{scheme}' in '{proxy}'. Expected http:// or https://.")
    if not parsed.hostname:
        raise ValueError(f"Invalid proxy URL: {proxy}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid proxy port in '{proxy}': {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Invalid proxy port {port} in '{proxy}'.")
    return raw.rstrip("/")


def get_system_http_proxy() -> Optional[str]:
    """Return the active HTTP/HTTPS system or environment proxy, if any."""
    proxies = urllib.request.getproxies()
    for key in ("https", "http", "all"):
        candidate = proxies.get(key)
        if not candidate:
            continue
        raw = str(candidate).strip()
        if not raw:
            continue
        if "://" not in raw:
            raw = f"http://{raw}"
        parsed = urllib.parse.urlsplit(raw)
        if (parsed.scheme or "").lower() in ("http", "https") and parsed.hostname:
            return raw.rstrip("/")
    return None


def resolve_http_proxy(proxy: Optional[str] = None) -> Optional[str]:
    """Resolve explicit proxy (preferred) or fall back to system HTTP/HTTPS proxy."""
    if proxy is not None and str(proxy).strip():
        return normalize_proxy_url(proxy)
    return get_system_http_proxy()
