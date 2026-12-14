"""Background WebSocket stream sync manager for Binance OHLCV klines."""

from __future__ import annotations

import json
import threading
import time
from queue import Empty, SimpleQueue
from typing import Any, Dict, List, Optional, Tuple

from core.cache import (
    _atomic_write_json,
    _cache_file_path,
    _ratio_cache_file_path,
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
from core.cache.storage import _candle_write_lock, _publish_staged_json, _stage_json_write
from network.rest import _build_meta, _compute_ratio_result
from .cache_repair import CacheRepairResult, _file_stamp, repair_cached_series
from .client import _MiniWebSocket

_CACHE_CHECK_INTERVAL_SEC = 60.0
_WS_PING_IDLE_SEC = 25.0
_WS_PONG_TIMEOUT_SEC = 15.0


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

    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self.running = True
            self._thread = threading.Thread(
                target=self._loop,
                daemon=True,
                name="ohlcv-ws-sync",
            )
            self._thread.start()
            return True

    def stop(self) -> bool:
        with self._lock:
            if not self.running:
                return False
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=3.0)
        with self._lock:
            self.running = False
            self.connected = False
            self.connected_since = None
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
        market = params["market"]
        cache_dir = params["cache_dir"]
        cache_ratio = params["cache_ratio"]
        now_ms = int(time.time() * 1000)

        dirty_ivs_for_btc: set = set()
        dirty_syms: List[Tuple[str, str]] = list(dirty)

        for sym, iv in dirty_syms:
            entry = mem.get((sym, iv))
            if not entry or not entry.get("candles"):
                continue
            path = _cache_file_path(cache_dir, market, sym, iv)
            stamp_key = (market, sym, iv)
            with _candle_write_lock(path):
                candles = entry["candles"]
                cur_stamp = _file_stamp(path)
                prev_stamp = self._written_stamps.get(stamp_key)
                if cur_stamp is not None and cur_stamp != prev_stamp:
                    on_disk = read_cached_ohlcv(sym, iv, market=market, cache_dir=cache_dir)
                    if on_disk:
                        # An external writer (e.g. MCP gap repair) updated the file since our last flush.
                        merged = {c["timestamp"]: c for c in candles}
                        for candle in on_disk["candles"]:
                            ts = candle["timestamp"]
                            if ts >= candles[0]["timestamp"]:
                                live = merged.get(ts)
                                if live is None or (candle.get("is_closed") and not live.get("is_closed")):
                                    merged[ts] = candle
                        candles = [merged[ts] for ts in sorted(merged)]
                        if params["cache_limit"] > 0:
                            candles = candles[-params["cache_limit"]:]
                        entry["candles"] = candles
                endpoint = entry.get("meta", {}).get("endpoint", f"wss://{market}")
                entry["meta"] = _build_meta(candles, market, endpoint, sym, iv, now_ms)
                _atomic_write_json(path, entry)
                new_stamp = _file_stamp(path)
                if new_stamp is not None:
                    self._written_stamps[stamp_key] = new_stamp
            if sym == "BTCUSDT":
                dirty_ivs_for_btc.add(iv)

        has_btc = "BTCUSDT" in [normalize_symbol(s) for s in params["symbols"]]
        if cache_ratio and has_btc:
            ratio_targets: set = set()
            for sym, iv in dirty_syms:
                if sym != "BTCUSDT":
                    ratio_targets.add((sym, iv))
            for iv in dirty_ivs_for_btc:
                for sym, cached_iv in mem.keys():
                    if sym != "BTCUSDT" and cached_iv == iv:
                        ratio_targets.add((sym, iv))
            for sym, iv in ratio_targets:
                num_res = mem.get((sym, iv))
                den_res = mem.get(("BTCUSDT", iv))
                if num_res and den_res and num_res.get("candles") and den_res.get("candles"):
                    ratio_res = _compute_ratio_result(num_res, den_res)
                    ratio_path = _ratio_cache_file_path(cache_dir, market, sym, "BTCUSDT", iv)
                    with _stage_json_write(ratio_path, ratio_res) as staged:
                        with self._ratio_write_lock, _candle_write_lock(ratio_path):
                            _publish_staged_json(staged, ratio_path)

        dirty.difference_update(dirty_syms)
        with self._lock:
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
        candle_count = len(mem[(sym, iv)]["candles"])
        with self._lock:
            self.messages += 1
            self._live_ticks[(market, sym, iv)] = {
                "close": candle["close"],
                "updated_at_ms": now_ms,
                "count": candle_count,
            }
        self._emit_ws_event()
        if self._on_live_tick is not None:
            self._on_live_tick(market, sym, iv, candle["close"], now_ms)
        return bool(candle["is_closed"])

    def _loop(self) -> None:
        try:
            self._run_connections()
        finally:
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
                    args=(params, pairs, cancel, self._stop_event, repairs, publish_pending, self._ratio_write_lock),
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
                    self._written_stamps.clear()
                    for sym, iv in pairs:
                        cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=params["cache_dir"])
                        if cached and cached["candles"]:
                            mem[(sym, iv)] = cached
                            st = _file_stamp(_cache_file_path(params["cache_dir"], market, sym, iv))
                            if st is not None:
                                self._written_stamps[(market, sym, iv)] = st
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
            return {
                "running": self.running,
                "connected": self.connected,
                "ws_uptime_sec": ws_uptime_sec,
                "cycles": self.cycles,
                "messages": self.messages,
                "last_sync_utc": self.last_sync_utc,
                "last_error": self.last_error,
                "cache_repairs": sorted(self._cache_repairs),
                "cache_repair_errors": dict(self._cache_repair_errors),
            }
