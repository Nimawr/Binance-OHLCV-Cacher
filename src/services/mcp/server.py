"""Zero-dependency local HTTP MCP (Model Context Protocol) server."""

from __future__ import annotations

import json
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional

from core.config import APP_VERSION, DEFAULT_CACHE_DIR
from .tools import call_tool, get_tool_definitions

MCP_PROTOCOL_VERSION = "2025-03-26"
DEFAULT_MCP_PORT = 8081


def _jsonrpc_result(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


class McpDispatcher:
    """Stateless JSON-RPC 2.0 dispatcher for MCP requests."""

    def __init__(
        self,
        *,
        cache_dir: str = DEFAULT_CACHE_DIR,
        timeout: int = 15,
        proxy: Optional[str] = None,
        get_params: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        self._cache_dir = cache_dir
        self._timeout = timeout
        self._proxy = proxy
        self._get_params = get_params

    def _runtime_opts(self) -> Dict[str, Any]:
        if self._get_params is not None:
            params = self._get_params()
            return {
                "cache_dir": str(params.get("cache_dir", self._cache_dir)),
                "timeout": int(params.get("timeout", self._timeout)),
                "proxy": params.get("proxy", self._proxy),
            }
        return {
            "cache_dir": self._cache_dir,
            "timeout": self._timeout,
            "proxy": self._proxy,
        }

    def handle_message(self, msg: Any) -> Optional[Any]:
        """Handle a parsed JSON-RPC 2.0 message or batch. Returns None for notifications."""
        if isinstance(msg, list):
            if not msg:
                return _jsonrpc_error(None, -32600, "Invalid Request: empty batch.")
            responses = []
            for item in msg:
                res = self.handle_single(item)
                if res is not None:
                    responses.append(res)
            return responses if responses else None
        return self.handle_single(msg)

    def handle_single(self, req: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
            req_id = req.get("id") if isinstance(req, dict) else None
            return _jsonrpc_error(req_id, -32600, "Invalid Request: expected JSON-RPC 2.0 object.")

        req_id = req.get("id")
        is_notification = "id" not in req
        method = req.get("method")
        if not isinstance(method, str) or not method:
            return None if is_notification else _jsonrpc_error(req_id, -32600, "Invalid Request: missing method.")

        params = req.get("params")
        if params is not None and not isinstance(params, dict):
            return None if is_notification else _jsonrpc_error(req_id, -32602, "Invalid params: expected object.")
        params = params or {}

        if method == "notifications/initialized" or method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion")
                proto = str(client_proto) if isinstance(client_proto, str) and client_proto else MCP_PROTOCOL_VERSION
                result = {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "binance-ohlcv-cacher",
                        "version": APP_VERSION,
                    },
                }
                return None if is_notification else _jsonrpc_result(req_id, result)

            if method == "ping":
                return None if is_notification else _jsonrpc_result(req_id, {})

            if method == "tools/list":
                result = {"tools": get_tool_definitions()}
                return None if is_notification else _jsonrpc_result(req_id, result)

            if method == "tools/call":
                tool_name = params.get("name")
                if not isinstance(tool_name, str) or not tool_name:
                    return None if is_notification else _jsonrpc_error(req_id, -32602, "Missing tool 'name'.")
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    return None if is_notification else _jsonrpc_error(req_id, -32602, "'arguments' must be an object.")
                opts = self._runtime_opts()
                try:
                    tool_output = call_tool(
                        tool_name,
                        arguments,
                        cache_dir=opts["cache_dir"],
                        timeout=opts["timeout"],
                        proxy=opts["proxy"],
                    )
                    if isinstance(tool_output, dict) and "_mcp_content" in tool_output:
                        content_blocks = tool_output.pop("_mcp_content")
                    else:
                        content_blocks = [
                            {
                                "type": "text",
                                "text": json.dumps(tool_output, ensure_ascii=False),
                            }
                        ]
                    result = {
                        "content": content_blocks,
                        "structuredContent": tool_output,
                        "isError": False,
                    }
                except KeyError:
                    return None if is_notification else _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
                except Exception as exc:
                    result = {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    }
                return None if is_notification else _jsonrpc_result(req_id, result)

            return None if is_notification else _jsonrpc_error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            return None if is_notification else _jsonrpc_error(req_id, -32603, f"Internal error: {exc}")


def _make_mcp_http_handler(dispatcher: McpDispatcher, quiet: bool = True):
    class _McpHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            if not quiet:
                sys.stderr.write(f"[mcp] {fmt % args}\n")

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Mcp-Session-Id")

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/mcp", "/health"):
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
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown path: {path}"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path not in ("/", "/mcp"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown path: {path}"})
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

            resp = dispatcher.handle_message(msg)
            if resp is None:
                self.send_response(HTTPStatus.ACCEPTED)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(HTTPStatus.OK, resp)

    return _McpHttpHandler


class _McpServerManager:
    """Thread-safe lifecycle manager for the local HTTP MCP server."""

    def __init__(self, get_params: Callable[[], Dict[str, Any]]) -> None:
        self._get_params = get_params
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.running = False
        self.host = "127.0.0.1"
        self.port = DEFAULT_MCP_PORT
        self.last_error: Optional[str] = None

    def start(self, port: Optional[int] = None) -> bool:
        with self._lock:
            if self.running:
                return True
            params = self._get_params()
            target_port = int(port if port is not None else params.get("mcp_port", DEFAULT_MCP_PORT))
            try:
                dispatcher = McpDispatcher(get_params=self._get_params)
                handler_cls = _make_mcp_http_handler(dispatcher, quiet=True)
                srv = ThreadingHTTPServer((self.host, target_port), handler_cls)
            except Exception as exc:
                self.last_error = str(exc)
                self.running = False
                return False

            self._server = srv
            self.port = int(srv.server_address[1])
            self.last_error = None
            self.running = True
            self._thread = threading.Thread(target=srv.serve_forever, daemon=True, name="ohlcv-mcp-http")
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
