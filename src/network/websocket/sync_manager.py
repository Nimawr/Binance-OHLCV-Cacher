"""Background WebSocket stream sync manager for Binance OHLCV klines."""

from __future__ import annotations

import gc
import json
import sys
import threading
import time
from queue import Empty, SimpleQueue
from typing import Any, Dict, List, Optional, Tuple

from core.cache import (
    append_closed_candles_to_chunk,
    detect_candle_gaps,
    read_cached_ohlcv,
)
from core.config import (
    FUTURES_WS_HOSTS,
    SPOT_WS_HOSTS,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
)
from core.cache.storage import _result_with_candles, clear_json_cache
from network.rest import _compute_ratio_result
from .cache_repair import CacheRepairResult, repair_cached_series
from .client import _MiniWebSocket

_CACHE_CHECK_INTERVAL_SEC = 60.0
_WS_PING_IDLE_SEC = 25.0
_WS_PONG_TIMEOUT_SEC = 15.0


_ACTIVE_BG: Optional["_BackgroundSyncManager"] = None


_TICK_LISTENERS: List[Any] = []


def register_tick_listener(listener: Any) -> None:
    """Register a thread-safe callback receiving full kline tick dicts (idempotent)."""
    if listener not in _TICK_LISTENERS:
        _TICK_LISTENERS.append(listener)


def unregister_tick_listener(listener: Any) -> None:
    """Remove a previously registered kline tick callback."""
    try:
        _TICK_LISTENERS.remove(listener)
    except ValueError:
        pass


def set_active_bg(bg: Optional["_BackgroundSyncManager"]) -> None:
    global _ACTIVE_BG
    _ACTIVE_BG = bg


def get_active_bg() -> Optional["_BackgroundSyncManager"]:
    return _ACTIVE_BG


class _BackgroundSyncManager:
    """Stream Binance klines and use REST to recover incomplete local history."""

    def __init__(
        self, get_sync_params: Any, on_ws_event: Optional[Any] = None, on_live_tick: Optional[Any] = None,
    ) -> None:
        self._get_sync_params = get_sync_params
        self._on_ws_event = on_ws_event
        self._on_live_tick = on_live_tick
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._repair_thread: Optional[threading.Thread] = None
        self._ratio_write_lock = threading.Lock()
        self._lock = threading.Lock()
        self._live_ticks: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self._mem_candles: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self._mem_ratios: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self._flushed_closed_ts: Dict[Tuple[str, str, str], int] = {}
        self._force_flush: set[Tuple[str, str, str]] = set()
        self._cache_repairs: set[str] = set()
        self._cache_repair_errors: Dict[str, str] = {}
        self._written_stamps: Dict[Tuple[str, str, str], Tuple[int, int, int]] = {}
        self.running = False
        self.cycles = 0
        self.messages = 0
        self.connected = False
        self.connected_since: Optional[float] = None
        self.last_sync_utc: Optional[str] = None
        self.last_error: Optional[str] = None
        self._macro_thread: Optional[threading.Thread] = None
        self.macro_connected = False
        self.macro_connected_since: Optional[float] = None
        self.macro_messages = 0
        self.macro_last_error: Optional[str] = None

    def _emit_ws_event(self) -> None:
        if self._on_ws_event is not None:
            try:
                self._on_ws_event()
            except Exception:
                pass

    def get_live_tick(self, market: str, symbol: str, interval: str) -> Optional[Dict[str, Any]]:
        key = (market.strip().lower(), normalize_symbol(symbol), normalize_interval(interval))
        with self._lock:
            tick = self._live_ticks.get(key)
            return dict(tick) if tick is not None else None

    def live_ticks_snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {f"{m}:{s}:{iv}": dict(v) for (m, s, iv), v in self._live_ticks.items()}

    def get_live_candles(
        self,
        market: str,
        symbol: str,
        interval: str,
        limit: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return a thread-safe snapshot of in-memory live candles for (market, symbol, interval)."""
        key = (market.strip().lower(), normalize_symbol(symbol), normalize_interval(interval))
        with self._lock:
            entry = self._mem_candles.get(key)
            if not entry or not entry.get("candles"):
                return None
            candles = entry["candles"]
            if limit is not None and limit > 0 and len(candles) > limit:
                candles = candles[-limit:]
            copied = [dict(c) for c in candles]
            meta = dict(entry.get("meta") or {})
        return _result_with_candles({"meta": meta, "candles": []}, copied)

    def _refresh_mem_ratios_locked(self, market: str, sym: str, iv: str) -> None:
        """Update cached COIN/BTCUSDT ratio series in RAM (caller holds self._lock)."""
        if sym == "BTCUSDT":
            den = self._mem_candles.get((market, "BTCUSDT", iv))
            if not den or not den.get("candles"):
                return
            for (m, s, interval), num in list(self._mem_candles.items()):
                if m == market and interval == iv and s != "BTCUSDT" and num.get("candles"):
                    self._mem_ratios[(market, s, iv)] = _compute_ratio_result(num, den)
        else:
            num = self._mem_candles.get((market, sym, iv))
            den = self._mem_candles.get((market, "BTCUSDT", iv))
            if num and den and num.get("candles") and den.get("candles"):
                self._mem_ratios[(market, sym, iv)] = _compute_ratio_result(num, den)

    def get_live_ratio_candles(
        self,
        market: str,
        numerator: str,
        denominator: str = "BTCUSDT",
        interval: str = "1h",
        limit: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return cached RAM ratio if available, or compute on-the-fly from in-memory RAM series."""
        mkt = market.strip().lower()
        num_sym = normalize_symbol(numerator)
        den_sym = normalize_symbol(denominator)
        iv = normalize_interval(interval)
        if den_sym == "BTCUSDT":
            with self._lock:
                cached = self._mem_ratios.get((mkt, num_sym, iv))
                if cached and cached.get("candles"):
                    candles = cached["candles"]
                    if limit is not None and limit > 0 and len(candles) > limit:
                        candles = candles[-limit:]
                    return _result_with_candles({"meta": dict(cached["meta"]), "candles": []}, [dict(c) for c in candles])
        num_res = self.get_live_candles(mkt, num_sym, iv, limit=limit)
        den_res = self.get_live_candles(mkt, den_sym, iv, limit=limit)
        if not num_res or not den_res:
            return None
        return _compute_ratio_result(num_res, den_res)

    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self.running = True
            set_active_bg(self)
            self._thread = threading.Thread(
                target=self._loop,
                daemon=True,
                name="ohlcv-ws-sync",
            )
            self._thread.start()
            self._macro_thread = threading.Thread(
                target=self._macro_loop,
                daemon=True,
                name="ohlcv-macro-sync",
            )
            self._macro_thread.start()
            return True

    def stop(self) -> bool:
        with self._lock:
            if not self.running:
                return False
            self._stop_event.set()
            thread = self._thread
            macro_thread = self._macro_thread
        if thread and thread.is_alive():
            thread.join(timeout=3.0)
        if macro_thread and macro_thread.is_alive():
            macro_thread.join(timeout=3.0)
        with self._lock:
            self.running = False
            self.connected = False
            self.connected_since = None
            self.macro_connected = False
            self.macro_connected_since = None
            self._live_ticks.clear()
            self._cache_repairs.clear()
            self._cache_repair_errors.clear()
        self._emit_ws_event()
        return True

    def _connect_ws(self, market: str, streams: List[str], timeout: int, proxy: Optional[str]) -> _MiniWebSocket:
        hosts = FUTURES_WS_HOSTS if market == "futures" else SPOT_WS_HOSTS
        path = "/market/ws" if market == "futures" else "/ws"
        last_exc: Optional[Exception] = None
        for host, port in hosts:
            try:
                ws = _MiniWebSocket.connect(host, port, path, timeout=timeout, proxy=proxy)
                sub_msg = json.dumps({"method": "SUBSCRIBE", "params": streams, "id": 1})
                ws.send_text(sub_msg)
                return ws
            except Exception as exc:
                last_exc = exc
        raise ConnectionError(f"Failed to connect WebSocket ({market}): {last_exc}")

    def _merge_cache_repair(
        self,
        repair: CacheRepairResult,
        mem: Dict[Tuple[str, str], Dict[str, Any]],
        dirty: set,
        cache_limit: int,
    ) -> Optional[str]:
        if repair.error:
            return repair.error
        if repair.repaired is None:
            return None

        baseline = {int(c["timestamp"]): c for c in (repair.baseline or {}).get("candles", [])}
        merged = {int(c["timestamp"]): c for c in repair.repaired["candles"]}
        current = mem.get(repair.key, {}).get("candles", [])
        for candle in current:
            ts = int(candle["timestamp"])
            fetched = merged.get(ts)
            if fetched is None or candle != baseline.get(ts) or (candle.get("is_closed") and not fetched.get("is_closed")):
                merged[ts] = candle

        timestamps = sorted(merged)
        if cache_limit > 0:
            timestamps = timestamps[-cache_limit:]
        candles = [merged[ts] for ts in timestamps]
        if not candles:
            return "no candles available after REST sync"
        mem[repair.key] = {"meta": repair.repaired["meta"], "candles": candles}
        dirty.add(repair.key)
        params = self._get_sync_params()
        market = params["market"].strip().lower()
        if repair.repaired is not repair.baseline:
            self._force_flush.add((market, repair.key[0], repair.key[1]))
        with self._lock:
            self._mem_candles[(market, repair.key[0], repair.key[1])] = {
                "meta": dict(repair.repaired["meta"]),
                "candles": list(candles),
            }
            if params.get("cache_ratio"):
                self._refresh_mem_ratios_locked(market, repair.key[0], repair.key[1])

        gaps = detect_candle_gaps(candles, repair.key[1])
        if gaps:
            missing = sum(count for _, _, count in gaps)
            return f"{missing} missing candles after REST sync"
        return None

    def _flush_dirty(
        self,
        dirty: set,
        mem: Dict[Tuple[str, str], Dict[str, Any]],
        params: Dict[str, Any],
    ) -> None:
        if not dirty:
            return
        market = params["market"].strip().lower()
        cache_dir = params["cache_dir"]
        compress = bool(params.get("compress_history", True))
        now_ms = int(time.time() * 1000)
        dirty_syms: List[Tuple[str, str]] = list(dirty)
        flushed_any = False

        for sym, iv in dirty_syms:
            entry = mem.get((sym, iv))
            if not entry or not entry.get("candles"):
                continue
            candles = entry["candles"]
            if params["cache_limit"] > 0 and len(candles) > params["cache_limit"]:
                candles = candles[-params["cache_limit"]:]
                entry["candles"] = candles

            stamp_key = (market, sym, iv)
            force_sync = stamp_key in self._force_flush
            last_flushed = self._flushed_closed_ts.get(stamp_key, -1)
            new_closed = [
                c for c in candles
                if c.get("is_closed") and (force_sync or int(c["timestamp"]) > last_flushed)
            ]
            if new_closed:
                append_closed_candles_to_chunk(
                    sym, iv, market, cache_dir, new_closed, compress=compress,
                )
                self._flushed_closed_ts[stamp_key] = max(last_flushed, int(new_closed[-1]["timestamp"]))
                flushed_any = True
            self._force_flush.discard(stamp_key)

        dirty.difference_update(dirty_syms)
        with self._lock:
            if flushed_any:
                self.cycles += 1
            self.last_sync_utc = ms_to_iso(now_ms)
        self._emit_ws_event()

    def _apply_ws_message(
        self,
        msg: str,
        market: str,
        mem: Dict[Tuple[str, str], Dict[str, Any]],
        dirty: set,
        cache_limit: int,
    ) -> bool:
        """Parse one WS kline message and merge it into `mem`. Returns True if candle closed."""
        try:
            payload = json.loads(msg)
        except json.JSONDecodeError:
            return False
        if not isinstance(payload, dict):
            return False
        data = payload.get("data", payload)
        if not (isinstance(data, dict) and data.get("e") == "kline" and isinstance(data.get("k"), dict)):
            return False
        k = data["k"]
        sym = str(k.get("s", "")).upper()
        iv = str(k.get("i", ""))
        if not sym or not iv:
            return False

        ts = int(k["t"])
        candle = {
            "timestamp": ts,
            "datetime_utc": ms_to_iso(ts),
            "open": float(k["o"]),
            "high": float(k["h"]),
            "low": float(k["l"]),
            "close": float(k["c"]),
            "volume": float(k["v"]),
            "quote_volume": float(k.get("q", 0.0)),
            "trades": int(k.get("n", 0)),
            "is_closed": bool(k["x"]),
        }
        entry = mem.get((sym, iv))
        if entry is None:
            mem[(sym, iv)] = {"meta": {}, "candles": [candle]}
            dirty.add((sym, iv))
        else:
            candles = entry["candles"]
            if candles and int(candles[-1]["timestamp"]) == ts:
                if not candles[-1].get("is_closed") or candle["is_closed"]:
                    candles[-1] = candle
                    dirty.add((sym, iv))
            elif not candles or ts > int(candles[-1]["timestamp"]):
                if candles:
                    candles[-1]["is_closed"] = True
                candles.append(candle)
                if cache_limit > 0 and len(candles) > cache_limit:
                    del candles[:-cache_limit]
                dirty.add((sym, iv))

        now_ms = int(time.time() * 1000)
        mem_snapshot = list(mem[(sym, iv)]["candles"])
        mem_meta = dict(mem[(sym, iv)].get("meta") or {})
        candle_count = len(mem_snapshot)
        with self._lock:
            self.messages += 1
            self._mem_candles[(market, sym, iv)] = {
                "meta": mem_meta,
                "candles": mem_snapshot,
            }
            if self._get_sync_params().get("cache_ratio"):
                self._refresh_mem_ratios_locked(market, sym, iv)
            self._live_ticks[(market, sym, iv)] = {
                "close": candle["close"],
                "updated_at_ms": now_ms,
                "count": candle_count,
            }
        self._emit_ws_event()
        if _TICK_LISTENERS:
            tick_event = {
                "symbol": sym,
                "market": market,
                "interval": iv,
                "open": candle["open"],
                "high": candle["high"],
                "low": candle["low"],
                "close": candle["close"],
                "volume": candle["volume"],
                "is_closed": bool(candle["is_closed"]),
                "ts": ts,
            }
            for listener in list(_TICK_LISTENERS):
                try:
                    listener(tick_event)
                except Exception:
                    pass
        if self._on_live_tick is not None:
            self._on_live_tick(market, sym, iv, candle["close"], now_ms)
        return bool(candle["is_closed"])

    def _loop(self) -> None:
        try:
            self._run_connections()
        finally:
            if get_active_bg() is self:
                set_active_bg(None)
            with self._lock:
                self.running = False
                self.connected = False
                self.connected_since = None
                self._cache_repairs.clear()
                self._cache_repair_errors.clear()

    @staticmethod
    def _stream_config(params: Dict[str, Any]) -> Tuple[Any, ...]:
        return (
            params["market"].strip().lower(),
            tuple(dict.fromkeys(normalize_symbol(s) for s in params["symbols"])),
            tuple(dict.fromkeys(normalize_interval(iv) for iv in params["intervals"])),
            params["cache_dir"],
            params["cache_limit"],
            params["cache_ratio"],
            params["proxy"],
        )

    def _run_connections(self) -> None:
        backoff = 2.0
        next_cache_check = 0.0
        active_config = None
        repair_cancel = threading.Event()
        repairs: SimpleQueue[CacheRepairResult] = SimpleQueue()
        repair_errors: Dict[Tuple[str, str], str] = {}
        saved_on_flush: set[str] = set()
        mem: Dict[Tuple[str, str], Dict[str, Any]] = {}
        dirty: set = set()

        def flush_cache(params: Dict[str, Any]) -> None:
            self._flush_dirty(dirty, mem, params)
            if saved_on_flush:
                with self._lock:
                    self._cache_repairs.difference_update(saved_on_flush)
                saved_on_flush.clear()
                self._emit_ws_event()

        def service_cache(params: Dict[str, Any], pairs: List[Tuple[str, str]], connected: bool) -> bool:
            nonlocal next_cache_check
            if self._stop_event.is_set():
                return False
            market = params["market"].strip().lower()
            completed = []

            # Apply a bounded batch of repair results between live messages. The
            # socket thread owns both the in-memory candles and all cache writes.
            processed = 0
            while not connected or processed < 16:
                try:
                    repair = repairs.get_nowait()
                except Empty:
                    break
                error = self._merge_cache_repair(repair, mem, dirty, params["cache_limit"])
                if error:
                    repair_errors[repair.key] = error
                else:
                    repair_errors.pop(repair.key, None)
                    sym, iv = repair.key
                    key = f"{market}:{sym}:{iv}"
                    if repair.repaired is not None:
                        saved_on_flush.add(key)
                    else:
                        completed.append(key)
                processed += 1

            if processed:
                with self._lock:
                    self._cache_repairs.difference_update(completed)
                    self._cache_repair_errors = {
                        f"{market}:{s}:{iv}": err for (s, iv), err in repair_errors.items()
                    }
                    if repair_errors:
                        (sym, iv), error = next(iter(repair_errors.items()))
                        self.last_error = f"Cache {sym} {iv}: {error}"
                    elif self.last_error and self.last_error.startswith("Cache "):
                        self.last_error = None
                if completed or repair_errors:
                    self._emit_ws_event()

            now = time.monotonic()
            if (
                now >= next_cache_check
                and not (self._repair_thread and self._repair_thread.is_alive())
                and repairs.empty() and not saved_on_flush
            ):
                cancel = repair_cancel

                def publish_pending(pending: List[Tuple[str, str]]) -> None:
                    with self._lock:
                        if not cancel.is_set() and not self._stop_event.is_set():
                            self._cache_repairs = {f"{market}:{sym}:{iv}" for sym, iv in pending}
                    self._emit_ws_event()

                self._repair_thread = threading.Thread(
                    target=repair_cached_series,
                    args=(
                        params, pairs, cancel, self._stop_event, repairs,
                        publish_pending, self._ratio_write_lock, self.get_live_candles,
                    ),
                    daemon=True,
                    name="ohlcv-cache-repair",
                )
                self._repair_thread.start()
                next_cache_check = now + _CACHE_CHECK_INTERVAL_SEC
                return True
            return False

        try:
            while not self._stop_event.is_set():
                params = self._get_sync_params()
                config = self._stream_config(params)
                market, symbols, intervals = config[:3]
                pairs = [(sym, iv) for sym in symbols for iv in intervals]
                if config != active_config:
                    repair_cancel.set()
                    with self._lock:
                        self._cache_repairs.clear()
                        self._cache_repair_errors.clear()
                    repair_cancel = threading.Event()
                    repairs = SimpleQueue()
                    repair_errors.clear()
                    saved_on_flush.clear()
                    mem.clear()
                    dirty.clear()
                    self._flushed_closed_ts.clear()
                    with self._lock:
                        for mem_key in [k for k in self._mem_candles if k[0] != "macro"]:
                            del self._mem_candles[mem_key]
                        self._mem_ratios.clear()
                    clear_json_cache()
                    gc.collect()
                    for sym, iv in pairs:
                        cached = read_cached_ohlcv(
                            sym, iv, market=market, cache_dir=params["cache_dir"],
                            limit=params["cache_limit"] if params["cache_limit"] > 0 else None,
                        )
                        if cached and cached["candles"]:
                            mem[(sym, iv)] = cached
                            with self._lock:
                                self._mem_candles[(market, sym, iv)] = {
                                    "meta": dict(cached.get("meta") or {}),
                                    "candles": list(cached["candles"]),
                                }
                            closed_list = [c for c in cached["candles"] if c.get("is_closed")]
                            if closed_list:
                                self._flushed_closed_ts[(market, sym, iv)] = int(closed_list[-1]["timestamp"])
                    next_cache_check = 0.0
                    backoff = 2.0
                    active_config = config

                if not pairs:
                    self._stop_event.wait(timeout=1.0)
                    continue

                started_repair = service_cache(params, pairs, connected=False)
                ws: Optional[_MiniWebSocket] = None
                try:
                    flush_cache(params)
                    streams = [f"{sym.lower()}@kline_{iv}" for sym, iv in pairs]
                    ws = self._connect_ws(market, streams, params["timeout"], params["proxy"])
                    with self._lock:
                        self.connected = True
                        self.connected_since = time.monotonic()
                        self.last_error = None
                    self._emit_ws_event()
                    backoff = 2.0
                    if not started_repair and not (self._repair_thread and self._repair_thread.is_alive()):
                        next_cache_check = 0.0
                    last_flush = last_rx = time.monotonic()
                    ping_sent_at: Optional[float] = None

                    while not self._stop_event.is_set():
                        cur_params = self._get_sync_params()
                        if self._stream_config(cur_params) != config:
                            break

                        msg = ws.recv_text(timeout=1.0)
                        now_m = time.monotonic()
                        closed_candle = False
                        ws_rx = getattr(ws, "last_rx_monotonic", 0.0)
                        if msg is not None:
                            last_rx = now_m
                            ping_sent_at = None
                            closed_candle = self._apply_ws_message(msg, market, mem, dirty, params["cache_limit"])
                        elif ws_rx > last_rx:
                            last_rx = ws_rx
                            ping_sent_at = None
                        elif ping_sent_at is None:
                            if (now_m - last_rx) >= _WS_PING_IDLE_SEC:
                                ws.send_ping(b"keepalive")
                                ping_sent_at = now_m
                        elif (now_m - ping_sent_at) >= _WS_PONG_TIMEOUT_SEC:
                            raise ConnectionError("WebSocket keepalive PONG timed out (half-open connection).")

                        service_cache(cur_params, pairs, connected=True)
                        now_m = time.monotonic()
                        repair_flush_due = bool(saved_on_flush) and (
                            repairs.empty() or (now_m - last_flush) >= 0.35
                        )
                        if dirty and (closed_candle or repair_flush_due or (now_m - last_flush) >= 2.0):
                            flush_cache(cur_params)
                            last_flush = now_m

                except Exception as exc:
                    if not self._stop_event.is_set():
                        with self._lock:
                            self.connected = False
                            self.connected_since = None
                            self.last_error = f"WS: {exc}"
                        self._emit_ws_event()
                        self._stop_event.wait(timeout=backoff)
                        backoff = min(15.0, backoff * 1.5)
                finally:
                    if dirty:
                        try:
                            flush_cache(params)
                        except Exception:
                            pass
                    if ws is not None:
                        ws.close()
                    with self._lock:
                        self.connected = False
                        self.connected_since = None
        finally:
            # An in-flight HTTP request may finish after shutdown, but its
            # worker cannot publish another result or change a cache file.
            repair_cancel.set()

    def status_dict(self) -> Dict[str, Any]:
        with self._lock:
            ws_uptime_sec: Optional[float] = None
            if self.connected and self.connected_since is not None:
                ws_uptime_sec = max(0.0, time.monotonic() - self.connected_since)
            cache_ram_bytes = 0
            sample_candle_bytes: Optional[int] = None
            for entry in (*self._mem_candles.values(), *self._mem_ratios.values()):
                candles = entry.get("candles") or []
                cache_ram_bytes += sys.getsizeof(candles)
                if candles:
                    if sample_candle_bytes is None:
                        c0 = candles[0]
                        sample_candle_bytes = sys.getsizeof(c0) + sum(
                            sys.getsizeof(k) + sys.getsizeof(v) for k, v in c0.items()
                        )
                    cache_ram_bytes += len(candles) * sample_candle_bytes
            return {
                "running": self.running,
                "connected": self.connected,
                "ws_uptime_sec": ws_uptime_sec,
                "cycles": self.cycles,
                "messages": self.messages,
                "cache_ram_bytes": cache_ram_bytes,
                "last_sync_utc": self.last_sync_utc,
                "last_error": self.last_error,
                "cache_repairs": sorted(self._cache_repairs),
                "cache_repair_errors": dict(self._cache_repair_errors),
                "macro_connected": self.macro_connected,
                "macro_uptime_sec": (
                    max(0.0, time.monotonic() - self.macro_connected_since)
                    if self.macro_connected and self.macro_connected_since is not None
                    else None
                ),
                "macro_messages": self.macro_messages,
                "macro_last_error": self.macro_last_error,
            }

    # ------------------------------------------------------------------
    # Macro (CRYPTOCAP via TradingView) live sync
    # ------------------------------------------------------------------

    @staticmethod
    def _macro_config(params: Dict[str, Any]) -> Tuple[Any, ...]:
        from network.tradingview import macro_symbols_for

        raw_syms = params.get("macro_symbols")
        syms = tuple(dict.fromkeys(raw_syms if raw_syms is not None else macro_symbols_for(params["cache_dir"])))
        return (
            bool(params.get("macro_sync", True)),
            syms,
            tuple(dict.fromkeys(normalize_interval(iv) for iv in params["intervals"])),
            params["cache_dir"],
            params["cache_limit"],
            params.get("proxy"),
        )

    def _macro_publish(self, sym: str, iv: str, candles: List[Dict[str, Any]]) -> None:
        if not candles:
            return
        now_ms = int(time.time() * 1000)
        last = candles[-1]
        with self._lock:
            self.macro_messages += 1
            self._mem_candles[("macro", sym, iv)] = {
                "meta": {"exchange": "cryptocap", "market": "macro", "symbol": sym, "interval": iv},
                "candles": list(candles),
            }
            self._live_ticks[("macro", sym, iv)] = {
                "close": last["close"],
                "updated_at_ms": now_ms,
                "count": len(candles),
            }
        self._emit_ws_event()
        if _TICK_LISTENERS:
            tick_event = {
                "symbol": str(sym).upper(),
                "market": "macro",
                "interval": iv,
                "open": float(last["open"]),
                "high": float(last["high"]),
                "low": float(last["low"]),
                "close": float(last["close"]),
                "volume": float(last.get("volume", 0.0)),
                "is_closed": bool(last.get("is_closed", False)),
                "ts": int(last["timestamp"]),
            }
            for listener in list(_TICK_LISTENERS):
                try:
                    listener(tick_event)
                except Exception:
                    pass
        if self._on_live_tick is not None:
            try:
                self._on_live_tick("macro", sym, iv, last["close"], now_ms)
            except Exception:
                pass

    def _macro_loop(self) -> None:
        from core.cache.storage import write_historical_chunks
        from network.tradingview import TvMacroStream, macro_symbols_for, tv_resolution
        from .cache_repair import macro_bars_needed

        backoff = 3.0
        while not self._stop_event.is_set():
            params = self._get_sync_params()
            cfg = self._macro_config(params)
            if not cfg[0]:
                with self._lock:
                    self.macro_connected = False
                    self.macro_connected_since = None
                    for k in [k for k in self._live_ticks if k[0] == "macro"]:
                        del self._live_ticks[k]
                self._stop_event.wait(timeout=2.0)
                continue

            cache_dir = params["cache_dir"]
            cache_limit = int(params["cache_limit"])
            compress = bool(params.get("compress_history", True))
            symbols = list(cfg[1])
            intervals = [iv for iv in cfg[2] if tv_resolution(iv) is not None]
            if not symbols or not intervals:
                self._stop_event.wait(timeout=2.0)
                continue
            mem: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
            pairs: List[Tuple[str, str, int]] = []
            try:
                for sym in symbols:
                    for iv in intervals:
                        cached = read_cached_ohlcv(
                            sym, iv, market="macro", cache_dir=cache_dir,
                            limit=cache_limit if cache_limit > 0 else None,
                        )
                        if cached and cached.get("candles"):
                            mem[(sym, iv)] = list(cached["candles"])
                            closed = [c for c in cached["candles"] if c.get("is_closed")]
                            if closed:
                                self._flushed_closed_ts[("macro", sym, iv)] = int(closed[-1]["timestamp"])
                        pairs.append((sym, iv, macro_bars_needed(cache_dir, sym, iv, cache_limit)))
            except Exception as exc:
                with self._lock:
                    self.macro_last_error = f"Macro: {exc}"
                self._stop_event.wait(timeout=backoff)
                continue

            def _merge(sym: str, iv: str, incoming: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
                by_ts = {int(c["timestamp"]): c for c in mem.get((sym, iv), [])}
                for c in incoming:
                    by_ts[int(c["timestamp"])] = c
                ordered = sorted(by_ts)
                for ts in ordered[:-1]:
                    if not by_ts[ts].get("is_closed"):
                        by_ts[ts] = {**by_ts[ts], "is_closed": True}
                merged = [by_ts[ts] for ts in ordered]
                if cache_limit > 0 and len(merged) > cache_limit:
                    merged = merged[-cache_limit:]
                mem[(sym, iv)] = merged
                return merged

            def _flush_closed(sym: str, iv: str, merged: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> None:
                key = ("macro", sym, iv)
                last_flushed = self._flushed_closed_ts.get(key, -1)
                by_ts = {int(c["timestamp"]): c for c in merged}
                for c in incoming:
                    by_ts.setdefault(int(c["timestamp"]), c)
                new_closed = [
                    by_ts[ts] for ts in sorted(by_ts)
                    if by_ts[ts].get("is_closed") and ts > last_flushed
                ]
                if new_closed:
                    write_historical_chunks(sym, iv, "macro", cache_dir, new_closed, compress=compress)
                    self._flushed_closed_ts[key] = int(new_closed[-1]["timestamp"])
                    with self._lock:
                        self.cycles += 1
                        self.last_sync_utc = ms_to_iso(int(time.time() * 1000))

            def on_history(sym: str, iv: str, candles: List[Dict[str, Any]]) -> None:
                closed = [c for c in candles if c.get("is_closed")]
                if closed:
                    # Full history merge: fills tail + recent internal gaps (up to 5000 bars)
                    write_historical_chunks(sym, iv, "macro", cache_dir, closed, compress=compress)
                    key = ("macro", sym, iv)
                    self._flushed_closed_ts[key] = max(
                        self._flushed_closed_ts.get(key, -1), int(closed[-1]["timestamp"]),
                    )
                merged = _merge(sym, iv, candles)
                self._macro_publish(sym, iv, merged)

            def on_update(sym: str, iv: str, candles: List[Dict[str, Any]]) -> None:
                merged = _merge(sym, iv, candles)
                _flush_closed(sym, iv, merged, candles)
                self._macro_publish(sym, iv, merged)

            def _still_valid() -> bool:
                return self._macro_config(self._get_sync_params()) == cfg

            stream = TvMacroStream(
                pairs, on_history, on_update, self._stop_event,
                timeout=int(params.get("timeout", 15)), proxy=params.get("proxy"),
                should_continue=_still_valid,
            )
            try:
                with self._lock:
                    self.macro_connected = True
                    self.macro_connected_since = time.monotonic()
                    self.macro_last_error = None
                self._emit_ws_event()
                stream.run()
                backoff = 3.0
            except Exception as exc:
                if not self._stop_event.is_set():
                    with self._lock:
                        self.macro_connected = False
                        self.macro_connected_since = None
                        self.macro_last_error = f"Macro: {exc}"
                    self._emit_ws_event()
                    self._stop_event.wait(timeout=backoff)
                    backoff = min(30.0, backoff * 1.5)
            finally:
                with self._lock:
                    self.macro_connected = False
                    self.macro_connected_since = None
