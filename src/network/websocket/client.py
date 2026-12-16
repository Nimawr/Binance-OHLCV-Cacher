"""Zero-dependency RFC 6455 TLS WebSocket client."""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
import time
import urllib.parse
from typing import Optional

from network.proxy import resolve_http_proxy


class _MiniWebSocket:
    """Zero-dependency RFC 6455 TLS WebSocket client (supports HTTP CONNECT proxy & PING/PONG)."""

    def __init__(self, sock: ssl.SSLSocket, initial_buf: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(initial_buf)
        now = time.monotonic()
        self.last_rx_monotonic = now
        self.last_pong_monotonic = 0.0

    @classmethod
    def _resolve_proxy(cls, proxy: Optional[str]) -> Optional[str]:
        return resolve_http_proxy(proxy)

    @classmethod
    def connect(
        cls,
        host: str,
        port: int,
        path: str,
        timeout: int = 15,
        proxy: Optional[str] = None,
        origin: str = "https://www.binance.com",
    ) -> "_MiniWebSocket":
        effective_proxy = cls._resolve_proxy(proxy)
        if effective_proxy:
            parsed = urllib.parse.urlsplit(effective_proxy)
            p_host = parsed.hostname
            p_port = parsed.port or (443 if parsed.scheme == "https" else 8080)
            if not p_host:
                raise ValueError(f"Invalid proxy URL: {effective_proxy}")
            raw_sock = socket.create_connection((p_host, p_port), timeout=timeout)
            try:
                if parsed.scheme == "https":
                    raw_sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=p_host)
                connect_hdrs = [
                    f"CONNECT {host}:{port} HTTP/1.1",
                    f"Host: {host}:{port}",
                ]
                if parsed.username is not None:
                    creds = f"{urllib.parse.unquote(parsed.username)}:{urllib.parse.unquote(parsed.password or '')}"
                    b64 = base64.b64encode(creds.encode("utf-8")).decode("ascii")
                    connect_hdrs.append(f"Proxy-Authorization: Basic {b64}")
                raw_sock.sendall(("\r\n".join(connect_hdrs) + "\r\n\r\n").encode("ascii"))
                resp_buf = bytearray()
                while b"\r\n\r\n" not in resp_buf:
                    chunk = raw_sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("Proxy closed connection during CONNECT.")
                    resp_buf.extend(chunk)
                status_line = resp_buf.split(b"\r\n", 1)[0].decode("ascii", errors="ignore")
                parts = status_line.split()
                if len(parts) < 2 or parts[1] != "200":
                    raise ConnectionError(f"Proxy CONNECT failed: {status_line}")
            except Exception:
                try:
                    raw_sock.close()
                except Exception:
                    pass
                raise
        else:
            raw_sock = socket.create_connection((host, port), timeout=timeout)

        ctx = ssl.create_default_context()
        try:
            tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        except Exception:
            try:
                raw_sock.close()
            except Exception:
                pass
            raise
        tls_sock.settimeout(timeout)

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = host if port in (80, 443) else f"{host}:{port}"
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"Origin: {origin}\r\n"
            f"User-Agent: ai-agent-binance-ohlcv/2.0\r\n\r\n"
        )
        tls_sock.sendall(req.encode("ascii"))

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = tls_sock.recv(4096)
            if not chunk:
                tls_sock.close()
                raise ConnectionError("WebSocket handshake failed: EOF.")
            buf.extend(chunk)

        hdr_end = buf.index(b"\r\n\r\n") + 4
        hdr_text = bytes(buf[:hdr_end]).decode("ascii", errors="ignore")
        extra = bytes(buf[hdr_end:])
        first_line = hdr_text.split("\r\n", 1)[0]
        if "101" not in first_line:
            tls_sock.close()
            raise ConnectionError(f"WebSocket upgrade rejected: {first_line}")

        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in hdr_text:
            tls_sock.close()
            raise ConnectionError("WebSocket handshake failed: invalid Sec-WebSocket-Accept.")

        return cls(tls_sock, initial_buf=extra)

    def _recv_exact(self, n: int, timeout: float) -> bytes:
        self._sock.settimeout(timeout)
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket closed by remote host.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def send_ping(self, payload: bytes = b"keepalive") -> None:
        self._send_frame(0x9, payload)

    def recv_text(self, timeout: float = 2.0) -> Optional[str]:
        """Receive next text message (returns None on timeout, handles PING/PONG & fragmentation)."""
        frag_buf = bytearray()
        frag_opcode: Optional[int] = None
        while True:
            try:
                hdr = self._recv_exact(2, timeout=timeout)
            except (socket.timeout, TimeoutError, ssl.SSLWantReadError):
                if frag_opcode is None:
                    return None
                continue

            b1, b2 = hdr[0], hdr[1]
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2, timeout=5.0))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8, timeout=5.0))[0]

            mask_key = self._recv_exact(4, timeout=5.0) if masked else b""
            payload = self._recv_exact(length, timeout=10.0) if length else b""
            if masked and payload:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # CLOSE
                if len(payload) >= 2:
                    code = struct.unpack("!H", payload[:2])[0]
                    reason = payload[2:].decode("utf-8", errors="replace")
                    raise EOFError(f"WebSocket CLOSE ({code}): {reason or 'no reason'}")
                raise EOFError("WebSocket CLOSE frame received.")
            if opcode == 0x9:  # PING -> reply PONG
                self.last_rx_monotonic = time.monotonic()
                try:
                    self._send_frame(0xA, payload)
                except OSError:
                    pass
                continue
            if opcode == 0xA:  # PONG
                now = time.monotonic()
                self.last_rx_monotonic = now
                self.last_pong_monotonic = now
                continue

            if opcode in (0x1, 0x2):
                self.last_rx_monotonic = time.monotonic()
                if fin:
                    return payload.decode("utf-8", errors="replace")
                frag_opcode = opcode
                frag_buf = bytearray(payload)
            elif opcode == 0x0 and frag_opcode is not None:
                self.last_rx_monotonic = time.monotonic()
                frag_buf.extend(payload)
                if fin:
                    return bytes(frag_buf).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass
