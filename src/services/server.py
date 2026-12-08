"""Zero-dependency local REST API server for cached OHLCV data, summaries, and watchlist."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from core.cache import (
    _load_interactive_state,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
    sync_ratio_to_cache,
)
from core.config import APP_VERSION, DEFAULT_CACHE_DIR, DEFAULT_CACHE_LIMIT, ms_to_iso, normalize_interval, normalize_symbol
from network.websocket import _BackgroundSyncManager
from services.mcp.tools._common import read_cached_pair
from services.mcp.tools.get_multi_timeframe_summary import run as run_summary_tool
from services.mcp.tools.get_watchlist import run as run_watchlist_tool
from services.mcp.tools.health import run as run_health_tool


class _LocalApiContext:
    """Shared state and helpers for HTTP request handlers."""

    def __init__(
        self,
        args: argparse.Namespace,
        market_explicit: bool,
        with_ws: bool = True,
    ) -> None:
        self.args = args
        self.market_explicit = market_explicit
        self.cache_dir = str(getattr(args, "cache_dir", DEFAULT_CACHE_DIR))
        self.timeout = int(getattr(args, "timeout", 15))
        self.proxy = getattr(args, "proxy", None)
        self.started_at = time.monotonic()
        self.started_at_utc = ms_to_iso(int(time.time() * 1000))
        self._wl_path = Path(self.cache_dir) / "state.json"
        self._state_mtime: float = -1.0
        self._state = _load_interactive_state(self.cache_dir, args, market_explicit)
        self.bg: Optional[_BackgroundSyncManager] = None
        if with_ws and self._state.get("symbols"):
            self.bg = _BackgroundSyncManager(self.get_params)

    def get_state(self) -> Dict[str, Any]:
        try:
            mtime = self._wl_path.stat().st_mtime if self._wl_path.is_file() else 0.0
            if mtime != self._state_mtime:
                self._state = _load_interactive_state(self.cache_dir, self.args, self.market_explicit)
                self._state_mtime = mtime
        except Exception:
            pass
        return self._state

    def get_params(self) -> Dict[str, Any]:
        st = self.get_state()
        symbols = list(st.get("symbols", []))
        return {
            "market": st["market"],
            "intervals": list(st["intervals"]),
            "symbols": symbols,
            "cache_ratio": bool(st.get("cache_ratio", True)) and ("BTCUSDT" in symbols),
            "cache_dir": self.cache_dir,
            "cache_limit": int(st.get("cache_limit", getattr(self.args, "cache_limit", DEFAULT_CACHE_LIMIT))),
            "timeout": self.timeout,
            "proxy": self.proxy,
        }


def _make_handler(ctx: _LocalApiContext, quiet: bool = False):
    class _OhlcvApiHandler(BaseHTTPRequestHandler):
        server_version = f"BinanceOHLCVCacher/{APP_VERSION}"

        def log_message(self, format: str, *args: Any) -> None:
            if quiet:
                return
            ts = ms_to_iso(int(time.time() * 1000))
            sys.stdout.write(f"[{ts}] {self.address_string()} - {format % args}\n")
            sys.stdout.flush()

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "name": "Binance OHLCV Cacher Local REST API",
                            "version": APP_VERSION,
                            "endpoints": [
                                "GET /api/health",
                                "GET /api/watchlist",
                                "GET /api/ohlcv?symbol=BTCUSDT&interval=1h&market=futures&limit=100&vs=&btcpair=0",
                                "GET /api/ohlcv/<symbol>/<interval>",
                                "GET /api/summary?symbol=BTCUSDT&intervals=15m,1h,4h&btcpair=0&market=futures",
                            ],
                        },
                    )
                    return

                if path in ("/health", "/api/health"):
                    payload = run_health_tool({}, cache_dir=ctx.cache_dir)
                    payload["started_at_utc"] = ctx.started_at_utc
                    payload["uptime_sec"] = round(time.monotonic() - ctx.started_at, 2)
                    if ctx.bg is not None:
                        payload["websocket"] = ctx.bg.status_dict()
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/watchlist":
                    params = ctx.get_params()
                    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
                    payload = run_watchlist_tool({"market": market}, cache_dir=ctx.cache_dir)
                    payload["cache_limit"] = params["cache_limit"]
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/summary":
                    params = ctx.get_params()
                    raw_sym = qs.get("symbol", [""])[0]
                    if not raw_sym:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing 'symbol' parameter."})
                        return
                    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
                    raw_ivs = (qs.get("intervals", [""])[0] or "").strip()
                    intervals_arg = [s.strip() for s in raw_ivs.split(",") if s.strip()] if raw_ivs else None
                    btcpair = qs.get("btcpair", ["0"])[0].lower() in ("1", "true", "yes")
                    payload = run_summary_tool(
                        {
                            "symbol": raw_sym,
                            "intervals": intervals_arg,
                            "market": market,
                            "btcpair": btcpair,
                        },
                        cache_dir=ctx.cache_dir,
                    )
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/ohlcv" or path.startswith("/api/ohlcv/"):
                    params = ctx.get_params()
                    parts = [p for p in path.split("/") if p]
                    if len(parts) >= 4:
                        raw_sym = urllib.parse.unquote(parts[2])
                        raw_iv = urllib.parse.unquote(parts[3])
                    else:
                        raw_sym = qs.get("symbol", [""])[0]
                        raw_iv = qs.get("interval", [params["intervals"][0] if params["intervals"] else "1h"])[0]

                    if not raw_sym:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing 'symbol' parameter."})
                        return

                    sym = normalize_symbol(raw_sym)
                    iv = normalize_interval(raw_iv)
                    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
                    if market not in ("spot", "futures"):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "market must be 'spot' or 'futures'."})
                        return

                    limit = int(qs.get("limit", ["0"])[0] or 0)
                    btcpair = qs.get("btcpair", ["0"])[0].lower() in ("1", "true", "yes")
                    vs_raw = (qs.get("vs", [""])[0] or "").strip()

                    if btcpair:
                        eff_limit = limit if limit > 0 else 100
                        pair = read_cached_pair(
                            symbol=sym,
                            interval=iv,
                            market=market,
                            limit=eff_limit,
                            cache_dir=ctx.cache_dir,
                        )
                        if pair["coin_usdt"] is None and pair["coin_btc"] is None:
                            self._send_json(
                                HTTPStatus.NOT_FOUND,
                                {"error": f"No cached candles for {sym} {iv} ({market})."},
                            )
                            return
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "symbol": sym,
                                "interval": iv,
                                "market": market,
                                "btcpair": True,
                                "coin_usdt": pair["coin_usdt"],
                                "coin_btc": pair["coin_btc"],
                            },
                        )
                        return

                    if vs_raw:
                        den = normalize_symbol(vs_raw)
                        res = read_cached_ratio_ohlcv(
                            numerator=sym,
                            denominator=den,
                            interval=iv,
                            market=market,
                            cache_dir=ctx.cache_dir,
                            limit=limit if limit > 0 else None,
                        )
                        if res is None and den == "BTCUSDT":
                            sync_ratio_to_cache(
                                numerator=sym,
                                denominator="BTCUSDT",
                                interval=iv,
                                market=market,
                                cache_dir=ctx.cache_dir,
                            )
                            res = read_cached_ratio_ohlcv(
                                numerator=sym,
                                denominator=den,
                                interval=iv,
                                market=market,
                                cache_dir=ctx.cache_dir,
                                limit=limit if limit > 0 else None,
                            )
                        if res is None:
                            self._send_json(
                                HTTPStatus.NOT_FOUND,
                                {"error": f"No cached ratio for {sym}/{den} {iv} ({market})."},
                            )
                            return
                        self._send_json(HTTPStatus.OK, res)
                        return

                    res = read_cached_ohlcv(
                        symbol=sym,
                        interval=iv,
                        market=market,
                        cache_dir=ctx.cache_dir,
                        limit=limit if limit > 0 else None,
                    )
                    if res is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"error": f"No cached candles for {sym} {iv} ({market})."},
                        )
                        return
                    self._send_json(HTTPStatus.OK, res)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    return _OhlcvApiHandler


def create_api_server(
    args: argparse.Namespace,
    market_explicit: bool = False,
    host: str = "127.0.0.1",
    port: int = 8080,
    with_ws: bool = True,
    quiet: bool = False,
) -> tuple[ThreadingHTTPServer, _LocalApiContext]:
    """Create a ThreadingHTTPServer bound to (host, port) with shared cache/WS context."""
    ctx = _LocalApiContext(args, market_explicit=market_explicit, with_ws=with_ws)
    handler_cls = _make_handler(ctx, quiet=quiet)
    server = ThreadingHTTPServer((host, port), handler_cls)
    return server, ctx


class _LocalApiServerManager:
    """Manage an embedded local REST API HTTP server in a background thread for the TUI."""

    def __init__(self, get_params: Any, get_bg: Optional[Any] = None) -> None:
        self._get_params = get_params
        self._get_bg = get_bg
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.running = False
        self.host = "127.0.0.1"
        self.port = 8080
        self.last_error: Optional[str] = None

    def start(self, port: Optional[int] = None) -> bool:
        with self._lock:
            if self.running:
                return True
            params = self._get_params()
            target_port = int(port if port is not None else params.get("api_port", 8080))
            ns = argparse.Namespace(
                market=params["market"],
                intervals=",".join(params["intervals"]),
                cache_dir=params["cache_dir"],
                cache_limit=params["cache_limit"],
                proxy=params.get("proxy"),
                timeout=params.get("timeout", 15),
            )
            try:
                ctx = _LocalApiContext(ns, market_explicit=True, with_ws=False)
                if self._get_bg is not None:
                    ctx.bg = self._get_bg()
                handler_cls = _make_handler(ctx, quiet=True)
                srv = ThreadingHTTPServer((self.host, target_port), handler_cls)
            except Exception as exc:
                self.last_error = str(exc)
                self.running = False
                return False

            self._server = srv
            self.port = int(srv.server_address[1])
            self.last_error = None
            self.running = True
            self._thread = threading.Thread(target=srv.serve_forever, daemon=True, name="ohlcv-rest-api")
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            th = self._thread
            self._server = None
            self._thread = None
            self.running = False
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if th is not None:
            th.join(timeout=2.0)

    def restart(self, port: int) -> bool:
        was_running = self.running
        self.stop()
        if was_running:
            return self.start(port=port)
        self.port = int(port)
        return True


def run_api_server(
    args: argparse.Namespace,
    market_explicit: bool = False,
    host: str = "127.0.0.1",
    port: int = 8080,
    with_ws: bool = True,
) -> int:
    """Run the local REST API server until SIGINT/SIGTERM."""
    server, ctx = create_api_server(
        args,
        market_explicit=market_explicit,
        host=host,
        port=port,
        with_ws=with_ws,
    )
    actual_host, actual_port = server.server_address[:2]

    def _shutdown_handler(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _shutdown_handler)
    signal.signal(signal.SIGTERM, _shutdown_handler)

    if ctx.bg is not None:
        ctx.bg.start()

    print(f"Local REST API listening on http://{actual_host}:{actual_port}", flush=True)
    print(f"  Health    : http://{actual_host}:{actual_port}/api/health", flush=True)
    print(f"  Watchlist : http://{actual_host}:{actual_port}/api/watchlist", flush=True)
    print(f"  OHLCV     : http://{actual_host}:{actual_port}/api/ohlcv?symbol=BTCUSDT&interval=1h", flush=True)
    print(f"  Indicators: http://{actual_host}:{actual_port}/api/indicators?symbol=BTCUSDT&interval=1h", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("\nStopping REST API server...", flush=True)
        server.shutdown()
        server.server_close()
        if ctx.bg is not None:
            ctx.bg.stop()
        print("Server stopped.", flush=True)
    return 0
