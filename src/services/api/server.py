"""HTTP server lifecycle, TUI manager, and foreground runner for the local REST API."""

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
from typing import Any, Dict, Optional

from core.config import APP_VERSION, ms_to_iso
from services.mcp.server import MCP_PROTOCOL_VERSION, McpDispatcher, _jsonrpc_error
from services.mcp.tools import get_tool_definitions
from .context import _LocalApiContext
from .routes import dispatch_get
from .stream import parse_stream_params, serve_sse_stream


def _make_handler(ctx: _LocalApiContext, quiet: bool = False, enforce_flags: bool = False):
    mcp_dispatcher = McpDispatcher(cache_dir=ctx.cache_dir, timeout=ctx.timeout, proxy=ctx.proxy)

    class _OhlcvApiHandler(BaseHTTPRequestHandler):
        server_version = f"BinanceOHLCVCacher/{APP_VERSION}"

        def log_message(self, format: str, *args: Any) -> None:
            if quiet:
                return
            ts = ms_to_iso(int(time.time() * 1000))
            sys.stdout.write(f"[{ts}] {self.address_string()} - {format % args}\n")

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Mcp-Session-Id")

        def _send_json(self, status: HTTPStatus, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)

        def _service_flags(self, params: Dict[str, Any]) -> tuple[bool, bool, bool]:
            if not enforce_flags:
                return True, True, True
            return (
                bool(params.get("api_enabled", False)),
                bool(params.get("mcp_enabled", False)),
                bool(params.get("sse_enabled", False)),
            )

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(int(HTTPStatus.NO_CONTENT))
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                params = ctx.get_params()
                api_on, mcp_on, sse_on = self._service_flags(params)

                if path == "/mcp":
                    if not mcp_on:
                        self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "MCP server is disabled in settings."})
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "name": "binance-ohlcv-cacher",
                            "version": APP_VERSION,
                            "protocol": "mcp-http",
                            "protocolVersion": MCP_PROTOCOL_VERSION,
                            "endpoint": "/mcp",
                            "toolsCount": len(get_tool_definitions()),
                        },
                    )
                    return

                if path == "/sse":
                    if not sse_on:
                        self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "SSE stream is disabled in settings."})
                        return
                    market, symbols, intervals = parse_stream_params(
                        qs,
                        params.get("symbols", []),
                        params.get("macro_symbols", []),
                    )
                    serve_sse_stream(
                        self,
                        ctx.broadcaster,
                        market=market,
                        symbols=symbols,
                        intervals=intervals,
                    )
                    return

                if path not in ("/", "/health", "/api/health") and not api_on:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "REST API is disabled in settings."})
                    return

                status, payload = dispatch_get(ctx, path, qs)
                if path == "/" and isinstance(payload, dict):
                    payload = {
                        **payload,
                        "services": {"api": api_on, "mcp": mcp_on, "sse": sse_on},
                    }
                self._send_json(status, payload)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path != "/mcp":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
                return
            params = ctx.get_params()
            _, mcp_on, _ = self._service_flags(params)
            if not mcp_on:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "MCP server is disabled in settings."})
                return
            try:
                content_len = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                content_len = 0
            raw = self.rfile.read(content_len) if content_len > 0 else b""
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, _jsonrpc_error(None, -32700, f"Parse error: {exc}"))
                return
            resp = mcp_dispatcher.handle_message(msg)
            if resp is None:
                self.send_response(int(HTTPStatus.ACCEPTED))
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(HTTPStatus.OK, resp)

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
        self._ctx: Optional[_LocalApiContext] = None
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
                handler_cls = _make_handler(ctx, quiet=True, enforce_flags=True)
                srv = ThreadingHTTPServer((self.host, target_port), handler_cls)
            except Exception as exc:
                self.last_error = str(exc)
                self.running = False
                return False

            self._server = srv
            self._ctx = ctx
            self.port = int(srv.server_address[1])
            self.last_error = None
            self.running = True
            self._thread = threading.Thread(target=srv.serve_forever, daemon=True, name="ohlcv-rest-api")
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            ctx = self._ctx
            th = self._thread
            self._server = None
            self._ctx = None
            self._thread = None
            self.running = False
        if ctx is not None:
            ctx.broadcaster.close_all()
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
    print(f"  Stream    : http://{actual_host}:{actual_port}/sse?intervals=1m,15m&market=futures", flush=True)
    print(f"  MCP       : http://{actual_host}:{actual_port}/mcp", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping local REST API server...", flush=True)
    finally:
        ctx.broadcaster.close_all()
        server.server_close()
        if ctx.bg is not None:
            ctx.bg.stop()
    return 0
