"""Low-level terminal ANSI palette, raw key reading, and screen helpers."""

from __future__ import annotations

import os
import re
import select
import socket
import sys
import threading
import time
from typing import Any, Optional

try:
    import termios
    import tty
except ImportError:
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

from core.config import APP_VERSION


class _C:
    """ANSI color palette (auto-disabled when stdout is not a TTY)."""

    ENABLED = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

    @classmethod
    def init(cls) -> None:
        if os.name == "nt" and cls.ENABLED:
            try:
                import ctypes

                kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                handle = kernel32.GetStdHandle(-11)
                mode = ctypes.c_ulong()
                if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                    kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            except Exception:
                pass

    @classmethod
    def _code(cls, seq: str) -> str:
        return seq if cls.ENABLED else ""

    @classmethod
    def wrap(cls, text: str, *codes: str) -> str:
        if not cls.ENABLED or not codes:
            return text
        return "".join(codes) + text + "\x1b[0m"


_C.init()
RESET = _C._code("\x1b[0m")
BOLD = _C._code("\x1b[1m")
DIM = _C._code("\x1b[2m")
CYAN = _C._code("\x1b[36m")
BRIGHT_CYAN = _C._code("\x1b[96m")
GREEN = _C._code("\x1b[32m")
BRIGHT_GREEN = _C._code("\x1b[92m")
YELLOW = _C._code("\x1b[33m")
BRIGHT_YELLOW = _C._code("\x1b[93m")
ORANGE = _C._code("\x1b[38;5;208m")
RED = _C._code("\x1b[31m")
BRIGHT_RED = _C._code("\x1b[91m")
MAGENTA = _C._code("\x1b[35m")
BLUE = _C._code("\x1b[34m")
WHITE = _C._code("\x1b[97m")
BG_SELECT = _C._code("\x1b[48;5;24m")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

APP_TITLE = f"Binance OHLCV Cacher v{APP_VERSION} — Nima Ramezani (@NimawR)"
APP_HEADER_TITLE = f"Binance OHLCV Cacher v{APP_VERSION}"
APP_GITHUB_URL = "https://github.com/Nimawr/Binance-OHLCV-Cacher"
APP_DESCRIPTION_LINES = ("Created by Nima Ramezani",)


def _pad_ansi(text: str, width: int) -> str:
    vis_len = len(_ANSI_RE.sub("", text))
    return text + (" " * max(0, width - vis_len))


def _clear_screen() -> None:
    if sys.stdout.isatty():
        # Erase display first, then erase scrollback (macOS Terminal.app pushes
        # viewport lines to scrollback on \x1b[2J, so \x1b[3J must come after).
        sys.stdout.write("\x1b[H\x1b[2J\x1b[3J\x1b[H")
        sys.stdout.flush()


def _enter_alt_screen() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h\x1b[H")
        sys.stdout.flush()


def _exit_alt_screen() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()


def _parse_posix_key_bytes(fd: int, data: bytes) -> str:
    if not data:
        raise EOFError
    if data[0:1] == b"\x03":
        raise KeyboardInterrupt
    if data[0:1] == b"\x04":
        raise EOFError
    if data[0:1] in (b"\r", b"\n"):
        return "ENTER"
    if data[0:1] in (b"\x7f", b"\x08"):
        return "BACKSPACE"
    if data[0:1] == b"\x1b":
        if len(data) == 1:
            r, _, _ = select.select([fd], [], [], 0.03)
            if r:
                data = data + os.read(fd, 31)
        if data.startswith(b"\x1b[<"):
            while data[-1:] not in (b"M", b"m"):
                r, _, _ = select.select([fd], [], [], 0.02)
                if not r:
                    break
                chunk = os.read(fd, 64)
                if not chunk:
                    break
                data = data + chunk
            semi = data.find(b";", 3)
            if semi > 3:
                try:
                    btn = int(data[3:semi])
                except ValueError:
                    return "NOOP"
                if btn == 64:
                    return "WHEEL_UP"
                if btn == 65:
                    return "WHEEL_DOWN"
            return "NOOP"
        if data.startswith(b"\x1b[M"):
            if len(data) < 6:
                r, _, _ = select.select([fd], [], [], 0.02)
                if r:
                    data = data + os.read(fd, 32)
            if len(data) >= 4:
                cb = data[3]
                if cb == 96:
                    return "WHEEL_UP"
                if cb == 97:
                    return "WHEEL_DOWN"
            return "NOOP"
        if data.startswith(b"\x1b[5~"):
            return "PGUP"
        if data.startswith(b"\x1b[6~"):
            return "PGDN"
        if len(data) >= 3 and data[1:2] in (b"[", b"O"):
            code = data[2:3]
            return {b"A": "UP", b"B": "DOWN", b"C": "RIGHT", b"D": "LEFT"}.get(code, "ESC")
        return "ESC"
    return data[0:1].decode("utf-8", errors="ignore")


def _read_key() -> str:
    """Read a single keypress on POSIX or Windows."""
    if os.name == "nt" and msvcrt is not None:
        ch = msvcrt.getwch()
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch in ("\r", "\n"):
            return "ENTER"
        if ch == "\x1b":
            return "ESC"
        if ch in ("\x08",):
            return "BACKSPACE"
        if ch in ("\xe0", "\x00"):
            code = msvcrt.getwch()
            return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT"}.get(code, "")
        return ch

    if termios is not None and tty is not None:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            data = os.read(fd, 256)
            return _parse_posix_key_bytes(fd, data)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    line = input().strip()
    return line or "ENTER"


def _pause(msg: str = "Press Enter or any key to continue...") -> None:
    print(f"\n{DIM}{msg}{RESET}", end="", flush=True)
    if sys.stdin.isatty():
        try:
            _read_key()
        except (KeyboardInterrupt, EOFError):
            pass
        print()
    else:
        try:
            input()
        except EOFError:
            pass


class _TtyNoEcho:
    """Keep POSIX terminal in non-canonical no-echo mode (preserving OPOST) across live renders."""

    def __init__(self) -> None:
        self._fd: Optional[int] = None
        self._old: Any = None

    def __enter__(self) -> "_TtyNoEcho":
        self.enable()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.restore()

    def enable(self) -> None:
        if os.name == "nt" or termios is None or not sys.stdin.isatty():
            return
        if self._old is not None:
            return
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ECHO | termios.ICANON)
        new[6][termios.VMIN] = 1
        new[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, new)
        self._fd = fd
        self._old = old

    def restore(self) -> None:
        if self._old is not None and self._fd is not None and termios is not None:
            try:
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)
            except Exception:
                pass
        self._fd = None
        self._old = None


def _wait_key_timeout(
    timeout_sec: float = 1.0,
    wake_fd: Optional[int] = None,
    wake_event: Optional[threading.Event] = None,
    keep_tty_mode: bool = False,
    wake_socket: Optional[socket.socket] = None,
) -> Optional[str]:
    """Wait up to `timeout_sec` for a keypress on TTY (or wake signal); return key name or None."""
    if os.name == "nt" and msvcrt is not None:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if msvcrt.kbhit():
                return _read_key()
            if wake_event is not None and wake_event.is_set():
                return None
            if wake_socket is not None:
                if select.select([wake_socket], [], [], 0.05)[0]:
                    return None
            else:
                time.sleep(0.05)
        return None

    if termios is not None and tty is not None and sys.stdin.isatty():
        fd = sys.stdin.fileno()
        fds = [fd] + ([wake_fd] if wake_fd is not None else [])
        if wake_socket is not None:
            fds.append(wake_socket)
        if keep_tty_mode:
            r, _, _ = select.select(fds, [], [], timeout_sec)
            if not r or fd not in r:
                return None
            data = os.read(fd, 256)
            return _parse_posix_key_bytes(fd, data)
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            r, _, _ = select.select(fds, [], [], timeout_sec)
            if not r or fd not in r:
                return None
            data = os.read(fd, 256)
            return _parse_posix_key_bytes(fd, data)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    return None


def _set_terminal_title(title: str) -> None:
    """Set the terminal/console window title on macOS, Linux, and Windows."""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass
    if sys.stdout.isatty():
        try:
            sys.stdout.write(f"\033]0;{title}\007")
            sys.stdout.flush()
        except OSError:
            pass


def _format_duration(seconds: Optional[float]) -> str:
    """Format elapsed seconds as HH:MM:SS (or Xd HH:MM:SS), or '--' if None."""
    if seconds is None:
        return "--"
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{mins:02d}:{secs:02d}"
    return f"{hours:02d}:{mins:02d}:{secs:02d}"
