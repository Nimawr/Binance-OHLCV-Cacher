"""Background WebSocket stream sync manager for Binance OHLCV klines."""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from core.cache import (
    _atomic_write_json,
    _cache_file_path,
    _ratio_cache_file_path,
    detect_candle_gaps,
    read_cached_ohlcv,
    sync_watchlist,
)
from core.config import (
    FUTURES_WS_HOSTS,
    SPOT_WS_HOSTS,
    _interval_to_ms,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
)
from network.rest import _build_meta, _compute_ratio_result
from .client import _MiniWebSocket


class _BackgroundSyncManager:
    """Streams live Binance WebSocket klines into local JSON cache with zero REST polling."""

    def __init__(self, get_sync_params: Any, on_ws_event: Optional[Any] = None) -> None:
        self._get_sync_params = get_sync_params
        self._on_ws_event = on_ws_event
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._live_ticks: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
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
            if self.running and self._thread and self._thread.is_alive():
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

    def _seed_and_load(
        self,
        params: Dict[str, Any],
        target_symbols: List[str],
        intervals: List[str],
    ) -> Dict[Tuple[str, str], Dict[str, Any]]:
        market = params["market"]
        cache_dir = params["cache_dir"]
        cache_limit = params["cache_limit"]
        now_ms = int(time.time() * 1000)

        min_len = min(cache_limit, 50) if cache_limit > 0 else 50
        stale_pairs: List[Tuple[str, str]] = []
        for sym in target_symbols:
            for iv in intervals:
                cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=cache_dir)
                if not cached or len(cached.get("candles", [])) < min_len:
                    stale_pairs.append((sym, iv))
                    continue
                if detect_candle_gaps(cached["candles"], iv):
                    stale_pairs.append((sym, iv))
                    continue
                iv_ms = _interval_to_ms(iv)
                last_candle_ts = int(cached["candles"][-1]["timestamp"])
                fetched_ms = int(cached.get("meta", {}).get("fetched_at_ms") or 0)
                if (now_ms - last_candle_ts) >= iv_ms and (now_ms - fetched_ms) >= iv_ms:
                    stale_pairs.append((sym, iv))

        if stale_pairs:
            try:
                summary = sync_watchlist(
                    symbols=target_symbols,
                    intervals=intervals,
                    market=market,
                    cache_ratio=params["cache_ratio"],
                    cache_dir=cache_dir,
                    cache_limit=cache_limit,
                    timeout=params["timeout"],
                    proxy=params["proxy"],
                    pairs=stale_pairs,
                )
                with self._lock:
                    self.last_sync_utc = summary["synced_at_utc"]
                    if summary["errors"]:
                        first = summary["errors"][0]
                        n_err = len(summary["errors"])
                        prefix = f"[{n_err} errors] " if n_err > 1 else ""
                        self.last_error = f"Seed {prefix}{first['symbol']} {first['interval']}: {first['error']}"
            except Exception as exc:
                with self._lock:
                    self.last_error = f"Seed error: {exc}"

        mem: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for sym in target_symbols:
            for iv in intervals:
                cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=cache_dir)
                if cached and cached.get("candles"):
                    mem[(sym, iv)] = cached
        return mem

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
        dirty.clear()

        for sym, iv in dirty_syms:
            entry = mem.get((sym, iv))
            if not entry or not entry.get("candles"):
                continue
            candles = entry["candles"]
            endpoint = entry.get("meta", {}).get("endpoint", f"wss://{market}")
            entry["meta"] = _build_meta(candles, market, endpoint, sym, iv, now_ms)
            _atomic_write_json(_cache_file_path(cache_dir, market, sym, iv), entry)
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
                    _atomic_write_json(
                        _ratio_cache_file_path(cache_dir, market, sym, "BTCUSDT", iv),
                        ratio_res,
                    )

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
        return bool(candle["is_closed"])

    def _loop(self) -> None:
        backoff = 2.0
        while not self._stop_event.is_set():
            params = self._get_sync_params()
            raw_syms = list(params["symbols"])
            if not raw_syms:
                with self._lock:
                    self.connected = False
                    self.connected_since = None
                self._stop_event.wait(timeout=1.0)
                continue

            target_symbols: List[str] = []
            for s in raw_syms:
                ns = normalize_symbol(s)
                if ns not in target_symbols:
                    target_symbols.append(ns)
            intervals = [normalize_interval(iv) for iv in params["intervals"]]
            streams = [f"{sym.lower()}@kline_{iv}" for sym in target_symbols for iv in intervals]
            config_sig = (params["market"], tuple(target_symbols), tuple(intervals), params["proxy"])

            ws: Optional[_MiniWebSocket] = None
            dirty: set = set()
            mem: Dict[Tuple[str, str], Dict[str, Any]] = {}
            try:
                market_key = str(params["market"]).strip().lower()
                ws = self._connect_ws(market_key, streams, params["timeout"], params["proxy"])
                with self._lock:
                    self.connected = True
                    self.connected_since = time.monotonic()
                    self.last_error = None
                self._emit_ws_event()
                backoff = 2.0
                cache_limit = int(params["cache_limit"])

                mem = self._seed_and_load(params, target_symbols, intervals)
                if self._stop_event.is_set():
                    break

                while True:
                    buffered_msg = ws.recv_text(timeout=0.05)
                    if buffered_msg is None:
                        break
                    self._apply_ws_message(buffered_msg, market_key, mem, dirty, cache_limit)
                if dirty:
                    self._flush_dirty(dirty, mem, params)

                last_flush = time.monotonic()
                last_rx = time.monotonic()

                while not self._stop_event.is_set():
                    cur_params = self._get_sync_params()
                    cur_syms: List[str] = []
                    for s in cur_params["symbols"]:
                        ns = normalize_symbol(s)
                        if ns not in cur_syms:
                            cur_syms.append(ns)
                    cur_ivs = [normalize_interval(iv) for iv in cur_params["intervals"]]
                    cur_sig = (cur_params["market"], tuple(cur_syms), tuple(cur_ivs), cur_params["proxy"])
                    if cur_sig != config_sig:
                        self._flush_dirty(dirty, mem, cur_params)
                        break

                    msg = ws.recv_text(timeout=1.0)
                    closed_candle = False
                    if msg is not None:
                        last_rx = time.monotonic()
                        closed_candle = self._apply_ws_message(msg, market_key, mem, dirty, cache_limit)
                    elif (time.monotonic() - last_rx) >= 25.0:
                        ws._send_frame(0x9, b"keepalive")
                        last_rx = time.monotonic()

                    now_m = time.monotonic()
                    if dirty and (closed_candle or (now_m - last_flush) >= 2.0):
                        self._flush_dirty(dirty, mem, cur_params)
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
                        self._flush_dirty(dirty, mem, self._get_sync_params())
                    except Exception:
                        pass
                if ws is not None:
                    ws.close()
                with self._lock:
                    self.connected = False
                    self.connected_since = None

        with self._lock:
            self.running = False
            self.connected = False
            self.connected_since = None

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
            }
