"""Binance REST API client for OHLCV klines and synthetic ratio calculation."""

from __future__ import annotations

import http.client
import io
import json
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from core.config import (
    FUTURES_ENDPOINTS,
    SPOT_ENDPOINTS,
    _round_sig,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
    parse_time_to_ms,
)
from network.proxy import resolve_http_proxy

_SSL_CONTEXT = ssl.create_default_context()
_HTTP_POOL = threading.local()


def _build_opener(proxy: Optional[str]) -> urllib.request.OpenerDirector:
    effective_proxy = resolve_http_proxy(proxy)
    if effective_proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": effective_proxy, "https": effective_proxy})
        )
    return urllib.request.build_opener()


def _has_active_proxy(proxy: Optional[str]) -> bool:
    return resolve_http_proxy(proxy) is not None


def _get_pooled_connection(
    scheme: str,
    host: str,
    port: int,
    timeout: int,
) -> http.client.HTTPConnection:
    conns: Dict[Tuple[str, str, int], http.client.HTTPConnection] = getattr(_HTTP_POOL, "conns", None)  # type: ignore[assignment]
    if conns is None:
        conns = {}
        _HTTP_POOL.conns = conns
    key = (scheme, host, port)
    conn = conns.get(key)
    if conn is None:
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_SSL_CONTEXT)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conns[key] = conn
    else:
        conn.timeout = timeout
    return conn


def _drop_pooled_connection(scheme: str, host: str, port: int) -> None:
    conns: Optional[Dict[Tuple[str, str, int], http.client.HTTPConnection]] = getattr(_HTTP_POOL, "conns", None)
    if conns is None:
        return
    conn = conns.pop((scheme, host, port), None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _http_get_json(
    url: str,
    params: Dict[str, Any],
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Any:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    full_url = f"{url}?{query}"
    headers = {
        "User-Agent": "ai-agent-binance-ohlcv/2.0",
        "Accept": "application/json",
        "Connection": "keep-alive",
    }
    if _has_active_proxy(proxy):
        proxy_headers = dict(headers)
        proxy_headers["Connection"] = "close"
        req = urllib.request.Request(full_url, headers=proxy_headers)
        opener = _build_opener(proxy)
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    parsed = urllib.parse.urlsplit(full_url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    target = f"{parsed.path or '/'}?{parsed.query}" if parsed.query else (parsed.path or "/")

    for attempt in range(2):
        conn = _get_pooled_connection(scheme, host, port, timeout)
        try:
            conn.request("GET", target, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
        except (http.client.HTTPException, OSError):
            _drop_pooled_connection(scheme, host, port)
            if attempt == 0:
                continue
            raise

        if resp.status >= 400:
            if resp.status >= 500 or resp.will_close:
                _drop_pooled_connection(scheme, host, port)
            raise urllib.error.HTTPError(full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body))
        if resp.will_close:
            _drop_pooled_connection(scheme, host, port)
        return json.loads(body.decode("utf-8"))

    raise RuntimeError(f"Failed to fetch {full_url}")


def _fetch_batch(
    endpoints: List[str],
    params: Dict[str, Any],
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Tuple[List[List[Any]], str]:
    last_error: Optional[Exception] = None
    for endpoint in endpoints:
        for attempt in range(4):
            try:
                data = _http_get_json(endpoint, params, timeout=timeout, proxy=proxy)
                if isinstance(data, list):
                    return data, endpoint
                raise RuntimeError(f"Unexpected response from {endpoint}: {data}")
            except urllib.error.HTTPError as err:
                body = ""
                try:
                    body = err.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                if err.code in (429, 418) and attempt < 3:
                    retry_after = 2.0 * (2 ** attempt)
                    try:
                        hdr_val = err.headers.get("Retry-After") if err.headers else None
                        if hdr_val is not None:
                            retry_after = max(1.0, min(30.0, float(hdr_val)))
                    except Exception:
                        pass
                    time.sleep(retry_after)
                    last_error = err
                    continue
                if err.code in (403, 451) and endpoint != endpoints[-1]:
                    last_error = err
                    break
                raise RuntimeError(f"Binance API HTTP {err.code} from {endpoint}: {body}") from err
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as err:
                last_error = err
                if endpoint != endpoints[-1]:
                    break
                raise RuntimeError(f"Network/JSON error contacting {endpoint}: {err}") from err

    raise RuntimeError(f"All Binance endpoints failed. Last error: {last_error}")


def _build_meta(
    candles: List[Dict[str, Any]],
    market_key: str,
    used_endpoint: str,
    norm_symbol: str,
    norm_interval: str,
    now_ms: int,
) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "exchange": "binance",
        "market": market_key,
        "endpoint": used_endpoint,
        "symbol": norm_symbol,
        "interval": norm_interval,
        "count": len(candles),
        "fetched_at_utc": ms_to_iso(now_ms),
        "fetched_at_ms": now_ms,
    }
    if candles:
        first_open = candles[0]["open"]
        last_close = candles[-1]["close"]
        pct_change = ((last_close - first_open) / first_open * 100.0) if first_open else 0.0
        meta.update(
            {
                "start_utc": candles[0]["datetime_utc"],
                "end_utc": candles[-1]["datetime_utc"],
                "latest_close": last_close,
                "latest_candle_closed": candles[-1]["is_closed"],
                "period_high": max(c["high"] for c in candles),
                "period_low": min(c["low"] for c in candles),
                "period_change_pct": round(pct_change, 4),
            }
        )
    return meta


def fetch_ohlcv(
    symbol: str,
    interval: str = "1h",
    limit: int = 100,
    market: str = "spot",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Fetch OHLCV candles from Binance with automatic pagination.

    Returns a dictionary containing `meta` and `candles`.
    """
    norm_symbol = normalize_symbol(symbol)
    norm_interval = normalize_interval(interval)
    market_key = market.strip().lower()
    if market_key not in ("spot", "futures"):
        raise ValueError("Market must be 'spot' or 'futures'.")

    endpoints = SPOT_ENDPOINTS if market_key == "spot" else FUTURES_ENDPOINTS
    max_per_request = 1000 if market_key == "spot" else 1500

    start_ms = parse_time_to_ms(start_time)
    end_ms = parse_time_to_ms(end_time)
    if start_ms is not None and end_ms is not None and start_ms >= end_ms:
        raise ValueError("start_time must be earlier than end_time.")

    if limit <= 0:
        raise ValueError("limit must be a positive integer.")

    raw_rows: List[List[Any]] = []
    used_endpoint = endpoints[0]

    # Case 1: Forward pagination when start_time is specified
    if start_ms is not None:
        cursor = start_ms
        remaining = limit
        while remaining > 0:
            batch_limit = min(remaining, max_per_request)
            params: Dict[str, Any] = {
                "symbol": norm_symbol,
                "interval": norm_interval,
                "limit": batch_limit,
                "startTime": cursor,
                "endTime": end_ms,
            }
            batch, used_endpoint = _fetch_batch(endpoints, params, timeout=timeout, proxy=proxy)
            if not batch:
                break
            raw_rows.extend(batch)
            remaining -= len(batch)
            if len(batch) < batch_limit:
                break
            next_cursor = int(batch[-1][0]) + 1
            if end_ms is not None and next_cursor >= end_ms:
                break
            cursor = next_cursor
            time.sleep(0.05)

    # Case 2: Backward pagination (latest N candles, optionally ending at end_time)
    else:
        cursor_end = end_ms
        remaining = limit
        chunks: List[List[List[Any]]] = []
        while remaining > 0:
            batch_limit = min(remaining, max_per_request)
            params = {
                "symbol": norm_symbol,
                "interval": norm_interval,
                "limit": batch_limit,
                "endTime": cursor_end,
            }
            batch, used_endpoint = _fetch_batch(endpoints, params, timeout=timeout, proxy=proxy)
            if not batch:
                break
            chunks.append(batch)
            remaining -= len(batch)
            if len(batch) < batch_limit:
                break
            cursor_end = int(batch[0][0]) - 1
            time.sleep(0.05)

        for chunk in reversed(chunks):
            raw_rows.extend(chunk)

    dedup: Dict[int, List[Any]] = {int(row[0]): row for row in raw_rows}
    sorted_rows = [dedup[k] for k in sorted(dedup.keys())]

    now_ms = int(time.time() * 1000)
    candles: List[Dict[str, Any]] = []
    for row in sorted_rows:
        open_time = int(row[0])
        close_time = int(row[6])
        candles.append(
            {
                "timestamp": open_time,
                "datetime_utc": ms_to_iso(open_time),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
                "quote_volume": float(row[7]),
                "trades": int(row[8]),
                "is_closed": close_time < now_ms,
            }
        )

    meta = _build_meta(candles, market_key, used_endpoint, norm_symbol, norm_interval, now_ms)
    return {"meta": meta, "candles": candles}


# ---------------------------------------------------------------------------
# Per-Coin / Per-Timeframe Local JSON Cache & Incremental Sync
# ---------------------------------------------------------------------------

def _compute_ratio_result(num_res: Dict[str, Any], den_res: Dict[str, Any]) -> Dict[str, Any]:
    """Build synthetic ratio OHLCV dictionary from already-fetched numerator and denominator results."""
    num_meta = num_res["meta"]
    num_sym = num_meta["symbol"]
    den_sym = den_res["meta"]["symbol"]

    den_by_ts = {c["timestamp"]: c for c in den_res["candles"]}
    candles: List[Dict[str, Any]] = []
    for nc in num_res["candles"]:
        dc = den_by_ts.get(nc["timestamp"])
        if dc is None:
            continue
        if dc["open"] <= 0 or dc["high"] <= 0 or dc["low"] <= 0 or dc["close"] <= 0:
            continue

        o = nc["open"] / dc["open"]
        c = nc["close"] / dc["close"]
        h_raw = nc["high"] / dc["high"]
        l_raw = nc["low"] / dc["low"]
        high = max(o, h_raw, l_raw, c)
        low = min(o, h_raw, l_raw, c)

        candles.append(
            {
                "timestamp": nc["timestamp"],
                "datetime_utc": nc["datetime_utc"],
                "open": _round_sig(o, 8),
                "high": _round_sig(high, 8),
                "low": _round_sig(low, 8),
                "close": _round_sig(c, 8),
                "volume": nc["volume"],
                "quote_volume": _round_sig(nc.get("quote_volume", 0.0) / dc["close"], 8),
                "trades": nc.get("trades", 0),
                "is_closed": bool(nc["is_closed"] and dc["is_closed"]),
            }
        )

    dropped = (len(num_res["candles"]) - len(candles)) + (len(den_res["candles"]) - len(candles))
    meta: Dict[str, Any] = {
        "exchange": "binance",
        "market": num_meta["market"],
        "endpoint": num_meta.get("endpoint", "cache"),
        "symbol": f"{num_sym}/{den_sym}",
        "synthetic": True,
        "numerator": num_sym,
        "denominator": den_sym,
        "ratio_formula": f"{num_sym} / {den_sym}",
        "interval": num_meta["interval"],
        "count": len(candles),
        "dropped_unaligned": dropped,
        "fetched_at_utc": num_meta["fetched_at_utc"],
    }

    if candles:
        first_open = candles[0]["open"]
        last_close = candles[-1]["close"]
        pct_change = ((last_close - first_open) / first_open * 100.0) if first_open else 0.0
        meta.update(
            {
                "start_utc": candles[0]["datetime_utc"],
                "end_utc": candles[-1]["datetime_utc"],
                "latest_close": last_close,
                "latest_candle_closed": candles[-1]["is_closed"],
                "period_high": max(c["high"] for c in candles),
                "period_low": min(c["low"] for c in candles),
                "period_change_pct": round(pct_change, 4),
            }
        )

    return {"meta": meta, "candles": candles}

