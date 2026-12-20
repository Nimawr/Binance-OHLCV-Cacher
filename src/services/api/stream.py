"""Zero-dependency thread-safe SSE broadcaster and HTTP stream helper for live kline ticks."""

from __future__ import annotations

import json
import queue
import threading
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Optional, Sequence, Set

from core.config import normalize_interval, normalize_symbol

DEFAULT_HEARTBEAT_SEC = 15.0
MAX_SUBSCRIBER_QUEUE = 256
_SENTINEL = object()


def format_sse_tick(event: Dict[str, Any]) -> bytes:
    """Format a tick payload as a single-line SSE event frame."""
    payload = {
        "symbol": str(event["symbol"]).upper(),
        "market": str(event["market"]).lower(),
        "interval": str(event["interval"]),
        "open": float(event["open"]),
        "high": float(event["high"]),
        "low": float(event["low"]),
        "close": float(event["close"]),
        "volume": float(event["volume"]),
        "is_closed": bool(event["is_closed"]),
        "ts": int(event["ts"]),
    }
    data = json.dumps(payload, separators=(",", ":"))
    return f"event: tick\ndata: {data}\n\n".encode("utf-8")


@dataclass(frozen=True)
class _Subscriber:
    queue: "queue.Queue[Any]"
    market: str
    symbols: FrozenSet[str]
    intervals: FrozenSet[str]

    def matches(self, market: str, symbol: str, interval: str) -> bool:
        if self.market != market:
            return False
        if self.intervals and interval not in self.intervals:
            return False
        if self.symbols and symbol not in self.symbols:
            return False
        return True


class StreamBroadcaster:
    """Thread-safe in-process pub/sub broadcaster for live OHLCV tick events."""

    def __init__(self, max_queue_size: int = MAX_SUBSCRIBER_QUEUE) -> None:
        self._lock = threading.Lock()
        self._subscribers: Set[_Subscriber] = set()
        self._max_queue_size = max_queue_size

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def subscribe(
        self,
        *,
        market: str = "futures",
        symbols: Optional[Sequence[str]] = None,
        intervals: Optional[Sequence[str]] = None,
    ) -> _Subscriber:
        norm_mkt = (market or "futures").strip().lower()
        norm_syms = frozenset(normalize_symbol(s) for s in (symbols or ()) if str(s).strip())
        norm_ivs = frozenset(normalize_interval(iv) for iv in (intervals or ("1m",)) if str(iv).strip())
        sub = _Subscriber(
            queue=queue.Queue(maxsize=self._max_queue_size),
            market=norm_mkt,
            symbols=norm_syms,
            intervals=norm_ivs,
        )
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def close_all(self) -> None:
        """Signal all active SSE subscribers to terminate cleanly."""
        with self._lock:
            subs = list(self._subscribers)
        for sub in subs:
            try:
                sub.queue.put_nowait(_SENTINEL)
            except queue.Full:
                try:
                    sub.queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    sub.queue.put_nowait(_SENTINEL)
                except queue.Full:
                    pass

    def publish(self, event: Dict[str, Any]) -> int:
        """Broadcast a kline tick event to all matching subscribers.

        Returns the number of subscribers that received the frame.
        """
        with self._lock:
            if not self._subscribers:
                return 0
            subs = list(self._subscribers)

        market = str(event.get("market", "")).lower()
        symbol = str(event.get("symbol", "")).upper()
        interval = str(event.get("interval", ""))
        frame: Optional[bytes] = None
        delivered = 0

        for sub in subs:
            if not sub.matches(market, symbol, interval):
                continue
            if frame is None:
                frame = format_sse_tick(event)
            try:
                sub.queue.put_nowait(frame)
            except queue.Full:
                # Slow consumer: drop oldest frame so live ticks stay fresh and WS never blocks.
                try:
                    sub.queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    sub.queue.put_nowait(frame)
                except queue.Full:
                    continue
            delivered += 1
        return delivered


DEFAULT_BROADCASTER = StreamBroadcaster()


def parse_stream_params(
    qs: Dict[str, Sequence[str]],
    default_symbols: Sequence[str],
    default_macro_symbols: Sequence[str] = (),
) -> tuple[str, list[str], list[str]]:
    """Parse and validate GET /sse query params before opening the stream."""
    market = (qs.get("market", ["futures"])[0] or "futures").strip().lower()
    if market not in ("futures", "spot", "macro"):
        raise ValueError("'market' must be 'futures', 'spot', or 'macro'.")
    raw_syms = (qs.get("symbols", [""])[0] or "").strip()
    if raw_syms:
        symbols = [normalize_symbol(s.strip()) for s in raw_syms.split(",") if s.strip()]
    else:
        fallback = default_macro_symbols if market == "macro" else default_symbols
        symbols = [normalize_symbol(s) for s in fallback if str(s).strip()]
    raw_ivs = (qs.get("intervals", [""])[0] or "").strip()
    if raw_ivs:
        intervals = [normalize_interval(iv.strip()) for iv in raw_ivs.split(",") if iv.strip()]
    else:
        intervals = ["1m"]
    if not intervals:
        intervals = ["1m"]
    return market, symbols, intervals


def serve_sse_stream(
    handler: Any,
    broadcaster: StreamBroadcaster,
    *,
    market: str,
    symbols: Optional[Sequence[str]],
    intervals: Sequence[str],
    heartbeat_sec: float = DEFAULT_HEARTBEAT_SEC,
) -> None:
    """Write SSE headers and stream matching tick events until disconnect or shutdown."""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "keep-alive")
    handler.send_header("X-Accel-Buffering", "no")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()

    sub = broadcaster.subscribe(market=market, symbols=symbols, intervals=intervals)
    try:
        while True:
            try:
                item = sub.queue.get(timeout=heartbeat_sec)
            except queue.Empty:
                handler.wfile.write(b": ping\n\n")
                handler.wfile.flush()
                continue
            if item is _SENTINEL:
                break
            handler.wfile.write(item)
            handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        broadcaster.unsubscribe(sub)
