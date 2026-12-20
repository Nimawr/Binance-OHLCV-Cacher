"""Zero-dependency TradingView WebSocket client for CRYPTOCAP macro series (BTC.D, USDT.D, TOTAL*)."""

from __future__ import annotations

import json
import random
import re
import string
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.config import _interval_to_ms, ms_to_iso, normalize_interval
from network.websocket.client import _MiniWebSocket

TV_HOST = "data.tradingview.com"
TV_PORT = 443
TV_PATH = "/socket.io/websocket"
TV_ORIGIN = "https://www.tradingview.com"
TV_EXCHANGE = "CRYPTOCAP"
TV_MAX_BARS = 5000
DEFAULT_MACRO_SYMBOLS: Tuple[str, ...] = ("BTC.D", "USDT.D", "TOTAL", "TOTAL2", "TOTAL3")

# Binance-style interval -> TradingView resolution
TV_RESOLUTIONS: Dict[str, str] = {
    "1m": "1", "3m": "3", "5m": "5", "15m": "15", "30m": "30",
    "1h": "60", "2h": "120", "4h": "240", "6h": "360", "8h": "480", "12h": "720",
    "1d": "1D", "3d": "3D", "1w": "1W", "1M": "1M",
}

_FRAME_SPLIT = re.compile(r"~m~\d+~m~")
_IDLE_TIMEOUT_SEC = 45.0


def tv_resolution(interval: str) -> Optional[str]:
    return TV_RESOLUTIONS.get(normalize_interval(interval))


def tv_symbol(symbol: str) -> str:
    sym = symbol.strip().upper()
    return sym if ":" in sym else f"{TV_EXCHANGE}:{sym}"


def _rand_id(prefix: str, n: int = 12) -> str:
    return prefix + "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def _pack(method: str, params: List[Any]) -> str:
    body = json.dumps({"m": method, "p": params}, separators=(",", ":"))
    return f"~m~{len(body)}~m~{body}"


def _split_frame(frame: str) -> List[str]:
    return [p for p in _FRAME_SPLIT.split(frame) if p]


def bar_to_candle(v: List[Any], interval_ms: int, now_ms: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Convert a TradingView bar `[ts_sec, o, h, l, c, (v)]` into the cache candle dict."""
    if not isinstance(v, list) or len(v) < 5:
        return None
    try:
        ts = int(float(v[0])) * 1000
        candle = {
            "timestamp": ts,
            "datetime_utc": ms_to_iso(ts),
            "open": float(v[1]),
            "high": float(v[2]),
            "low": float(v[3]),
            "close": float(v[4]),
            "volume": float(v[5]) if len(v) > 5 and v[5] is not None else 0.0,
            "quote_volume": 0.0,
            "trades": 0,
        }
    except (TypeError, ValueError):
        return None
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    candle["is_closed"] = (ts + interval_ms) <= now_ms
    return candle


def connect_tv(timeout: int = 15, proxy: Optional[str] = None) -> _MiniWebSocket:
    ws = _MiniWebSocket.connect(TV_HOST, TV_PORT, TV_PATH, timeout=timeout, proxy=proxy, origin=TV_ORIGIN)
    ws.send_text(_pack("set_auth_token", ["unauthorized_user_token"]))
    return ws


def _subscribe(ws: _MiniWebSocket, chart_session: str, symbol: str, resolution: str, n_bars: int) -> None:
    ws.send_text(_pack("chart_create_session", [chart_session, ""]))
    ws.send_text(_pack(
        "resolve_symbol",
        [chart_session, "sym_1", "=" + json.dumps({"symbol": tv_symbol(symbol), "adjustment": "splits", "session": "regular"})],
    ))
    ws.send_text(_pack("create_series", [chart_session, "s1", "s1", "sym_1", resolution, max(1, min(TV_MAX_BARS, int(n_bars)))]))


def _iter_messages(ws: _MiniWebSocket, frame: str):
    """Yield decoded JSON messages from a raw frame and answer TradingView heartbeats."""
    for part in _split_frame(frame):
        if part.startswith("~h~"):
            ws.send_text(f"~m~{len(part)}~m~{part}")
            continue
        try:
            obj = json.loads(part)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def fetch_tv_history(
    symbol: str,
    interval: str,
    n_bars: int = TV_MAX_BARS,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Fetch up to 5000 recent bars for a CRYPTOCAP macro symbol (one-shot)."""
    resolution = tv_resolution(interval)
    if resolution is None:
        raise ValueError(f"Interval '{interval}' is not supported by TradingView.")
    iv_ms = _interval_to_ms(interval)
    ws = connect_tv(timeout=timeout, proxy=proxy)
    try:
        cs = _rand_id("cs_")
        _subscribe(ws, cs, symbol, resolution, n_bars)
        bars: Dict[int, Dict[str, Any]] = {}
        deadline = time.monotonic() + max(20.0, float(timeout) * 2)
        while time.monotonic() < deadline:
            frame = ws.recv_text(timeout=2.0)
            if frame is None:
                continue
            for obj in _iter_messages(ws, frame):
                m = obj.get("m")
                p = obj.get("p") or []
                if m == "timescale_update" and len(p) >= 2 and isinstance(p[1], dict):
                    now_ms = int(time.time() * 1000)
                    for item in (p[1].get("s1") or {}).get("s", []):
                        c = bar_to_candle(item.get("v"), iv_ms, now_ms)
                        if c:
                            bars[c["timestamp"]] = c
                elif m == "series_completed":
                    return [bars[ts] for ts in sorted(bars)]
                elif m in ("symbol_error", "series_error", "critical_error"):
                    raise ConnectionError(f"TradingView {m}: {p}")
        if bars:
            return [bars[ts] for ts in sorted(bars)]
        raise TimeoutError(f"TradingView history timed out for {symbol} {interval}.")
    finally:
        ws.close()


class TvMacroStream:
    """Single TradingView socket streaming many (symbol, interval) series.

    Callbacks:
      on_history(symbol, interval, candles)  -> initial/backfill bars after (re)subscribe
      on_update(symbol, interval, candles)   -> live bar updates (forming + newly closed)
    """

    def __init__(
        self,
        pairs: List[Tuple[str, str, int]],
        on_history: Callable[[str, str, List[Dict[str, Any]]], None],
        on_update: Callable[[str, str, List[Dict[str, Any]]], None],
        stop_event: threading.Event,
        timeout: int = 15,
        proxy: Optional[str] = None,
        should_continue: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.pairs = pairs
        self.on_history = on_history
        self.on_update = on_update
        self.stop_event = stop_event
        self.timeout = timeout
        self.proxy = proxy
        self.should_continue = should_continue
        self.messages = 0

    def run(self) -> None:
        ws = connect_tv(timeout=self.timeout, proxy=self.proxy)
        sessions: Dict[str, Tuple[str, str, int]] = {}
        try:
            for sym, iv, n_bars in self.pairs:
                res = tv_resolution(iv)
                if res is None:
                    continue
                cs = _rand_id("cs_")
                sessions[cs] = (sym, iv, _interval_to_ms(iv))
                _subscribe(ws, cs, sym, res, n_bars)

            last_rx = time.monotonic()
            while not self.stop_event.is_set():
                if self.should_continue is not None and not self.should_continue():
                    return
                frame = ws.recv_text(timeout=1.0)
                now_m = time.monotonic()
                if frame is None:
                    if now_m - last_rx > _IDLE_TIMEOUT_SEC:
                        raise ConnectionError("TradingView socket idle timeout.")
                    continue
                last_rx = now_m
                for obj in _iter_messages(ws, frame):
                    self._handle(obj, sessions)
        finally:
            ws.close()

    def _handle(self, obj: Dict[str, Any], sessions: Dict[str, Tuple[str, str, int]]) -> None:
        m = obj.get("m")
        p = obj.get("p") or []
        if m in ("timescale_update", "du") and len(p) >= 2 and isinstance(p[1], dict):
            info = sessions.get(p[0])
            if info is None:
                return
            sym, iv, iv_ms = info
            now_ms = int(time.time() * 1000)
            candles = []
            for item in (p[1].get("s1") or {}).get("s", []):
                c = bar_to_candle(item.get("v"), iv_ms, now_ms)
                if c:
                    candles.append(c)
            if not candles:
                return
            candles.sort(key=lambda c: c["timestamp"])
            self.messages += 1
            if m == "timescale_update":
                self.on_history(sym, iv, candles)
            else:
                self.on_update(sym, iv, candles)
        elif m in ("symbol_error", "series_error"):
            info = sessions.get(p[0]) if p else None
            label = f"{info[0]} {info[1]}" if info else "?"
            raise ConnectionError(f"TradingView {m} for {label}: {p[2:] if len(p) > 2 else p}")
        elif m == "critical_error":
            raise ConnectionError(f"TradingView critical_error: {p}")


def tv_symbol_exists(symbol: str, timeout: int = 10, proxy: Optional[str] = None) -> bool:
    """Return True if `CRYPTOCAP:<symbol>` resolves to bar data on TradingView."""
    try:
        bars = fetch_tv_history(symbol.strip().upper(), "1h", n_bars=1, timeout=timeout, proxy=proxy)
        return bool(bars)
    except Exception:
        return False


def macro_symbols_for(cache_dir: str) -> List[str]:
    """Default macro symbols plus any extra macro symbols already cached under data/macro/."""
    from pathlib import Path

    syms = list(DEFAULT_MACRO_SYMBOLS)
    root = Path(cache_dir) / "macro"
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            name = entry.name.upper()
            if entry.is_dir() and name not in syms:
                syms.append(name)
    return syms
