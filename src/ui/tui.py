"""Colored arrow-key Terminal UI (TUI) for interactive watchlist and sync management."""

from __future__ import annotations

import argparse
import os
import re
import select
import shutil
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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

from core.cache import (
    _get_ohlcv_smart,
    _load_interactive_state,
    _save_interactive_state,
    cleanup_orphaned_cache,
    fetch_ratio_ohlcv,
    format_bytes,
    get_cache_stats,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
    repair_watchlist_gaps,
    sync_watchlist,
)
from core.config import (
    APP_VERSION,
    DEFAULT_CACHE_LIMIT,
    ms_to_local,
    normalize_interval,
    normalize_symbol,
    parse_intervals_arg,
    parse_ratio_symbol,
    utc_iso_to_local,
)
from services.daemon import (
    clear_tui_pid,
    get_daemon_status,
    read_daemon_live_status,
    start_daemon_background,
    stop_daemon,
    write_tui_pid,
)
from core.formatters import _format_watch_line, format_output
from core.indicators import compute_indicators
from services.mcp.server import DEFAULT_MCP_PORT, _McpServerManager
from services.server import _LocalApiServerManager
from network.websocket import _BackgroundSyncManager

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
RED = _C._code("\x1b[31m")
BRIGHT_RED = _C._code("\x1b[91m")
MAGENTA = _C._code("\x1b[35m")
BLUE = _C._code("\x1b[34m")
WHITE = _C._code("\x1b[97m")
BG_SELECT = _C._code("\x1b[48;5;24m")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _pad_ansi(text: str, width: int) -> str:
    vis_len = len(_ANSI_RE.sub("", text))
    return text + (" " * max(0, width - vis_len))


def _clear_screen() -> None:
    if sys.stdout.isatty():
        # Erase display first, then erase scrollback (macOS Terminal.app pushes
        # viewport lines to scrollback on \x1b[2J, so \x1b[3J must come after).
        sys.stdout.write("\x1b[H\x1b[2J\x1b[3J\x1b[H")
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
            data = os.read(fd, 32)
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
) -> Optional[str]:
    """Wait up to `timeout_sec` for a keypress on TTY (or wake signal); return key name or None."""
    if os.name == "nt" and msvcrt is not None:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if msvcrt.kbhit():
                return _read_key()
            if wake_event is not None and wake_event.is_set():
                return None
            time.sleep(0.05)
        return None

    if termios is not None and tty is not None and sys.stdin.isatty():
        fd = sys.stdin.fileno()
        fds = [fd] + ([wake_fd] if wake_fd is not None else [])
        if keep_tty_mode:
            r, _, _ = select.select(fds, [], [], timeout_sec)
            if not r or fd not in r:
                return None
            data = os.read(fd, 32)
            return _parse_posix_key_bytes(fd, data)
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            r, _, _ = select.select(fds, [], [], timeout_sec)
            if not r or fd not in r:
                return None
            data = os.read(fd, 32)
            return _parse_posix_key_bytes(fd, data)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    return None


APP_TITLE = f"Binance OHLCV Cacher v{APP_VERSION} — Nima Ramezani (@NimawR)"
APP_HEADER_TITLE = f"Binance OHLCV Cacher v{APP_VERSION}"
APP_GITHUB_URL = "https://github.com/Nimawr/Binance-OHLCV-Cacher"
APP_DESCRIPTION_LINES = (
    "Created by Nima Ramezani",
)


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


class _InteractiveShell:
    def __init__(self, args: argparse.Namespace, market_explicit: bool) -> None:
        self.args = args
        self.market_explicit = market_explicit
        self.cache_dir = args.cache_dir
        self.timeout = args.timeout
        self.proxy = args.proxy
        self._started_at = time.monotonic()
        self._state_lock = threading.RLock()
        self._state_path = Path(self.cache_dir) / "state.json"
        self.state = _load_interactive_state(self.cache_dir, args, market_explicit)
        try:
            self._state_mtime = self._state_path.stat().st_mtime if self._state_path.is_file() else 0.0
        except OSError:
            self._state_mtime = 0.0
        self.cache_limit = int(self.state.get("cache_limit", args.cache_limit))
        self._wake_event = threading.Event()
        self._wake_r_fd: Optional[int] = None
        self._wake_w_fd: Optional[int] = None
        if os.name != "nt":
            try:
                r_fd, w_fd = os.pipe()
                os.set_blocking(r_fd, False)
                os.set_blocking(w_fd, False)
                self._wake_r_fd = r_fd
                self._wake_w_fd = w_fd
            except OSError:
                self._wake_r_fd = None
                self._wake_w_fd = None
        self.bg = _BackgroundSyncManager(self._sync_params, on_ws_event=self._notify_ui_wake)
        self.api_server = _LocalApiServerManager(self._sync_params, get_bg=lambda: self.bg)
        self.mcp_server = _McpServerManager(self._sync_params)

    def _notify_ui_wake(self) -> None:
        self._wake_event.set()
        if self._wake_w_fd is not None:
            try:
                os.write(self._wake_w_fd, b"1")
            except OSError:
                pass

    def _drain_ui_wake(self) -> None:
        self._wake_event.clear()
        if self._wake_r_fd is not None:
            while True:
                try:
                    chunk = os.read(self._wake_r_fd, 4096)
                    if not chunk:
                        break
                except OSError:
                    break

    def _close_wake_pipe(self) -> None:
        for attr in ("_wake_r_fd", "_wake_w_fd"):
            fd = getattr(self, attr, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, None)

    def _ui_refresh_config(self) -> Tuple[str, float]:
        with self._state_lock:
            mode = str(self.state.get("ui_refresh_mode", "timer")).lower()
            if mode not in ("ws", "timer", "manual"):
                mode = "timer"
            try:
                sec = float(self.state.get("ui_refresh_sec", 1.0))
            except (TypeError, ValueError):
                sec = 1.0
            sec = max(0.1, min(3600.0, sec))
            return mode, sec

    def _format_refresh_label(self) -> str:
        mode, sec = self._ui_refresh_config()
        if mode == "ws":
            return "Live (WS Message)"
        if mode == "manual":
            return "Manual (Keypress)"
        return f"Timer ({sec:g}s)"

    def _refresh_hint_prefix(self, mode: str, sec: float) -> str:
        if mode == "ws":
            return "Live (WS)  •  "
        if mode == "manual":
            return "Manual (r Refresh)  •  "
        return f"Live {sec:g}s  •  "

    def _wait_live_key(self, mode: str, sec: float, keep_tty_mode: bool = False) -> Optional[str]:
        if mode == "manual":
            return _read_key()
        if mode == "ws":
            return _wait_key_timeout(
                1.0,
                wake_fd=self._wake_r_fd,
                wake_event=self._wake_event,
                keep_tty_mode=keep_tty_mode,
            )
        return _wait_key_timeout(sec, keep_tty_mode=keep_tty_mode)

    def _reload_state_if_changed(self) -> None:
        try:
            mtime = self._state_path.stat().st_mtime if self._state_path.is_file() else 0.0
        except OSError:
            return
        with self._state_lock:
            if mtime != self._state_mtime:
                self.state = _load_interactive_state(self.cache_dir, self.args, self.market_explicit)
                self.cache_limit = int(self.state.get("cache_limit", self.args.cache_limit))
                self._state_mtime = mtime

    def _sync_params(self) -> Dict[str, Any]:
        self._reload_state_if_changed()
        with self._state_lock:
            symbols = list(self.state["symbols"])
            has_btc = "BTCUSDT" in symbols
            ratio_enabled = bool(self.state.get("cache_ratio", True)) and has_btc
            return {
                "symbols": symbols,
                "intervals": list(self.state["intervals"]),
                "market": self.state["market"],
                "cache_ratio": ratio_enabled,
                "cache_dir": self.cache_dir,
                "cache_limit": int(self.state.get("cache_limit", self.cache_limit)),
                "api_port": int(self.state.get("api_port", 8080)),
                "mcp_port": int(self.state.get("mcp_port", DEFAULT_MCP_PORT)),
                "timeout": self.timeout,
                "proxy": self.proxy,
            }

    def _save(self) -> None:
        with self._state_lock:
            _save_interactive_state(self.cache_dir, self.state)
            try:
                self._state_mtime = self._state_path.stat().st_mtime if self._state_path.is_file() else 0.0
            except OSError:
                pass

    def _box_inner_width(self) -> int:
        try:
            cols = shutil.get_terminal_size((104, 29)).columns
        except Exception:
            cols = 104
        return min(96, max(72, cols - 8))

    def _render_status_header(self, title: str) -> None:
        eol = "\x1b[K" if sys.stdout.isatty() else ""
        inner_w = self._box_inner_width()
        border_w = inner_w + 4  # 2 spaces padding on each side
        local_time = ms_to_local(int(time.time() * 1000))[11:]
        time_txt = local_time
        left_w = max(10, inner_w - len(time_txt) - 1)
        title_trimmed = title[:left_w]
        pad = " " * max(1, inner_w - len(title_trimmed) - len(time_txt))

        print(f"{BRIGHT_CYAN}{BOLD}╔{'═' * border_w}╗{RESET}{eol}")
        print(
            f"{BRIGHT_CYAN}{BOLD}║{RESET}  "
            f"{WHITE}{BOLD}{title_trimmed}{RESET}{pad}"
            f"{WHITE}{local_time}{RESET}  "
            f"{BRIGHT_CYAN}{BOLD}║{RESET}{eol}"
        )
        if title == APP_HEADER_TITLE:
            print(f"{BRIGHT_CYAN}{BOLD}╟{'─' * border_w}╢{RESET}{eol}")
            for desc_line in APP_DESCRIPTION_LINES:
                line_txt = desc_line[:inner_w]
                d_pad = " " * max(0, inner_w - len(line_txt))
                print(
                    f"{BRIGHT_CYAN}{BOLD}║{RESET}  "
                    f"{DIM}{line_txt}{RESET}{d_pad}  "
                    f"{BRIGHT_CYAN}{BOLD}║{RESET}{eol}"
                )
            gh_plain = f"GitHub : {APP_GITHUB_URL}"[:inner_w]
            gh_pad = " " * max(0, inner_w - len(gh_plain))
            print(
                f"{BRIGHT_CYAN}{BOLD}║{RESET}  "
                f"{DIM}GitHub :{RESET} {BRIGHT_CYAN}{APP_GITHUB_URL[:max(0, inner_w - 9)]}{RESET}{gh_pad}  "
                f"{BRIGHT_CYAN}{BOLD}║{RESET}{eol}"
            )
        print(f"{BRIGHT_CYAN}{BOLD}╚{'═' * border_w}╝{RESET}{eol}")
        with self._state_lock:
            show_status = bool(self.state.get("show_home_status", True))
        if show_status:
            print(eol)
            for line in self._bg_status_lines():
                print(f"{line}{eol}")

    def _begin_live_frame(self, last_size: Optional[Tuple[int, int]]) -> Tuple[int, int]:
        try:
            cur_size = shutil.get_terminal_size((104, 29))
            cur_wh = (cur_size.columns, cur_size.lines)
        except Exception:
            cur_wh = (104, 29)
        if last_size is not None and cur_wh != last_size:
            _clear_screen()
        sys.stdout.write("\x1b[?7l\x1b[H")
        sys.stdout.flush()
        return cur_wh

    @staticmethod
    def _end_live_frame(footer_text: str) -> None:
        eol = "\x1b[K"
        sys.stdout.write(f"\n{footer_text}{eol}\x1b[J\x1b[?7h")
        sys.stdout.flush()

    def _select_menu(
        self,
        title: str,
        items_or_builder: Any,
        allow_back: bool = True,
        initial_index: int = 0,
        refresh_sec: Optional[float] = None,
        info_builder: Optional[Any] = None,
        use_ui_refresh: bool = True,
        section_headers: Optional[Dict[str, str]] = None,
        section_end_keys: Optional[Sequence[str]] = None,
    ) -> Optional[str]:
        """
        Render an arrow-key navigable menu.
        `items_or_builder` may be a sequence of (key, label, hint) or a zero-arg callable.
        When `refresh_sec` is set on a TTY, re-renders live without flicker.
        """
        def _get_items() -> List[Tuple[str, str, str]]:
            return list(items_or_builder() if callable(items_or_builder) else items_or_builder)

        items = _get_items()
        if not items:
            return None

        idx = max(0, min(initial_index, len(items) - 1))

        if not sys.stdin.isatty():
            print(f"\n=== {title} ===")
            if info_builder is not None:
                for line in info_builder():
                    print(line)
            for i, (_, label, hint) in enumerate(items, start=1):
                h = f" - {hint}" if hint else ""
                print(f"  {i}. {label}{h}")
            try:
                raw = input("Select number (or 'b' back, 'q' quit): ").strip()
            except (KeyboardInterrupt, EOFError):
                return "__EXIT__"
            if not raw or raw.lower() in ("b", "back"):
                return None if allow_back else items[0][0]
            if raw.lower() in ("q", "quit", "exit"):
                return "__EXIT__"
            if raw.isdigit():
                n = int(raw) - 1
                if 0 <= n < len(items):
                    return items[n][0]
            for key, label, _ in items:
                if raw.lower() == key.lower() or raw.lower() == label.lower():
                    return key
            return None

        is_live = use_ui_refresh or (refresh_sec is not None and refresh_sec > 0)
        if is_live:
            _clear_screen()
        eol = "\x1b[K"
        last_term_size: Optional[Tuple[int, int]] = None

        with _TtyNoEcho():
            while True:
                if use_ui_refresh:
                    live_mode, live_sec = self._ui_refresh_config()
                elif refresh_sec is not None and refresh_sec > 0:
                    live_mode, live_sec = "timer", float(refresh_sec)
                else:
                    live_mode, live_sec = "manual", 1.0

                if is_live and live_mode == "ws":
                    self._drain_ui_wake()

                items = _get_items()
                if not items:
                    return None
                idx = max(0, min(idx, len(items) - 1))

                if is_live:
                    last_term_size = self._begin_live_frame(last_term_size)
                else:
                    _clear_screen()

                self._render_status_header(title)
                if info_builder is not None:
                    print(eol)
                    for line in info_builder():
                        print(f"{line}{eol}")
                print(eol)
                end_keys = set(section_end_keys or ())
                for i, (key_id, label, hint) in enumerate(items):
                    if section_headers and key_id in section_headers:
                        sec_title = section_headers[key_id]
                        bar = "─" * max(2, 65 - len(sec_title))
                        print(f"  {BRIGHT_CYAN}{BOLD}┌─ {sec_title} {bar}{RESET}{eol}")
                    num = f"{i + 1}."
                    if i == idx:
                        pointer = _C.wrap("❯", BRIGHT_CYAN, BOLD)
                        sel_label = _pad_ansi(label, 35)
                        if RESET:
                            sel_label = sel_label.replace(RESET, RESET + BG_SELECT + WHITE + BOLD)
                        lbl = _C.wrap(f" {num:<3} {sel_label}", BG_SELECT, WHITE, BOLD)
                        h_txt = f"  {CYAN}{hint}{RESET}" if hint else ""
                        print(f"  {pointer} {lbl}{h_txt}{eol}")
                    else:
                        lbl = f" {DIM}{num:<3}{RESET} {_pad_ansi(label, 35)}"
                        h_txt = f"  {DIM}{hint}{RESET}" if hint else ""
                        print(f"    {lbl}{h_txt}{eol}")
                    if key_id in end_keys:
                        print(f"  {DIM}└{'─' * 68}{RESET}{eol}")
                        print(eol)

                nav_hint = self._refresh_hint_prefix(live_mode, live_sec) if is_live else ""
                nav_hint += "↑/↓ Move  •  Enter Select  •  1-9 Quick Pick"
                if allow_back:
                    nav_hint += "  •  Esc/← Back"
                else:
                    nav_hint += "  •  q Quit"
                if is_live:
                    self._end_live_frame(f"{DIM}  {nav_hint}{RESET}")
                else:
                    print(f"\n{DIM}  {nav_hint}{RESET}", flush=True)

                try:
                    if is_live:
                        key = self._wait_live_key(live_mode, live_sec, keep_tty_mode=True)
                        if key is None:
                            continue
                    else:
                        key = _read_key()
                except KeyboardInterrupt:
                    if allow_back:
                        return None
                    return "__EXIT__"
                except EOFError:
                    return "__EXIT__"

                if is_live and key in ("r", "R"):
                    continue
                if key in ("UP", "k", "K"):
                    idx = (idx - 1) % len(items)
                elif key in ("DOWN", "j", "J"):
                    idx = (idx + 1) % len(items)
                elif key == "ENTER":
                    return items[idx][0]
                elif key in ("ESC", "LEFT", "BACKSPACE", "b", "B"):
                    if allow_back:
                        return None
                elif key in ("q", "Q"):
                    return None if allow_back else "__EXIT__"
                elif key.isdigit() and key != "0":
                    n = int(key) - 1
                    if 0 <= n < len(items):
                        return items[n][0]

    def _pick_coin(self, title: str, allow_custom: bool = True) -> Optional[str]:
        with self._state_lock:
            symbols = list(self.state["symbols"])
        items: List[Tuple[str, str, str]] = [
            (sym, sym, "cached watchlist coin") for sym in symbols
        ]
        if allow_custom:
            items.append(("__CUSTOM__", "Enter custom symbol...", "e.g. SOL, ETH, NEARUSDT/BTCUSDT"))
        items.append(("__BACK__", "Back", ""))
        choice = self._select_menu(title, items, allow_back=True)
        if choice is None or choice in ("__BACK__", "__EXIT__"):
            return None
        if choice == "__CUSTOM__":
            _clear_screen()
            self._render_status_header(title)
            try:
                raw = input(f"\n  {BRIGHT_CYAN}Symbol (e.g. SOL or NEARUSDT/BTCUSDT):{RESET} ").strip()
            except (KeyboardInterrupt, EOFError):
                return None
            return raw or None
        return choice

    def _pick_interval(self, title: str) -> Optional[str]:
        with self._state_lock:
            intervals = list(self.state["intervals"])
        items: List[Tuple[str, str, str]] = [
            (iv, iv, "tracked timeframe") for iv in intervals
        ]
        items.append(("__CUSTOM__", "Other timeframe...", "e.g. 1d, 2h, 30m"))
        items.append(("__BACK__", "Back", ""))
        choice = self._select_menu(title, items, allow_back=True)
        if choice is None or choice in ("__BACK__", "__EXIT__"):
            return None
        if choice == "__CUSTOM__":
            _clear_screen()
            self._render_status_header(title)
            try:
                raw = input(f"\n  {BRIGHT_CYAN}Timeframe:{RESET} ").strip()
            except (KeyboardInterrupt, EOFError):
                return None
            return normalize_interval(raw) if raw else None
        return choice

    # --- Actions ---

    def _render_watchlist_table(self, selected_idx: int = 0) -> List[str]:
        self._render_status_header("Home  ›  Watchlist")
        params = self._sync_params()
        symbols = params["symbols"]
        market = params["market"]
        intervals = params["intervals"]

        if not symbols:
            print(f"\n  {YELLOW}Watchlist is empty.{RESET} Press {BOLD}a{RESET} or {BOLD}Enter{RESET} to add coin(s).")
            return []

        print(
            f"\n    {BOLD}{'#':<3} {'SYMBOL':<12} {'MARKET':<9} {'PRICE':<13} {'TFs':<7} "
            f"{'BTC PAIR':<9} {'LAST UPDATED (LOCAL)'}{RESET}"
        )
        print(f"  {DIM}{'─' * 78}{RESET}")
        now_ms = int(time.time() * 1000)
        eol = "\x1b[K" if sys.stdout.isatty() else ""
        market_color = BRIGHT_GREEN if market == "futures" else BRIGHT_CYAN
        d_live = None if self.bg.running else read_daemon_live_status(self.cache_dir)
        d_ticks = (d_live or {}).get("live_ticks", {})

        for i, sym in enumerate(symbols):
            idx = i + 1
            cached_tfs: List[str] = []
            ratio_count = 0
            latest_price = "-"
            latest_price_ms = -1
            latest_upd_ms = 0
            for iv in intervals:
                cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=self.cache_dir)
                live = (
                    self.bg.get_live_tick(market, sym, iv)
                    if self.bg.running
                    else d_ticks.get(f"{market}:{sym}:{iv}")
                )
                if cached and cached.get("candles"):
                    cached_tfs.append(iv)
                    meta = cached.get("meta", {})
                    upd_ms = int(meta.get("fetched_at_ms") or meta.get("updated_at_ms") or 0)
                    close_val = meta.get("latest_close")
                    if live and int(live.get("updated_at_ms") or 0) >= upd_ms:
                        upd_ms = int(live["updated_at_ms"])
                        close_val = live.get("close", close_val)
                    if upd_ms > latest_upd_ms:
                        latest_upd_ms = upd_ms
                    if upd_ms >= latest_price_ms and close_val is not None:
                        latest_price_ms = upd_ms
                        latest_price = str(close_val)
                elif live:
                    cached_tfs.append(iv)
                    upd_ms = int(live.get("updated_at_ms") or 0)
                    if upd_ms > latest_upd_ms:
                        latest_upd_ms = upd_ms
                    if upd_ms >= latest_price_ms and live.get("close") is not None:
                        latest_price_ms = upd_ms
                        latest_price = str(live["close"])
                if sym != "BTCUSDT":
                    rc = read_cached_ratio_ohlcv(sym, "BTCUSDT", iv, market=market, cache_dir=self.cache_dir)
                    if rc and rc.get("candles"):
                        ratio_count += 1

            if latest_upd_ms:
                age_s = max(0, (now_ms - latest_upd_ms) // 1000)
                age_color = BRIGHT_GREEN if age_s < 120 else (YELLOW if age_s < 3600 else RED)
                upd_str = f"{ms_to_local(latest_upd_ms)} {age_color}({age_s}s ago){RESET}"
            else:
                upd_str = f"{RED}not cached{RESET}"

            tf_count = len(cached_tfs)
            if tf_count == len(intervals) and tf_count > 0:
                tf_str = _C.wrap(f"{f'{tf_count}/{len(intervals)}':<7}", BRIGHT_GREEN)
            elif tf_count > 0:
                tf_str = _C.wrap(f"{f'{tf_count}/{len(intervals)}':<7}", YELLOW)
            else:
                tf_str = _C.wrap(f"{'0':<7}", DIM)

            if sym == "BTCUSDT":
                ratio_str = _C.wrap(f"{'-':<9}", DIM)
            elif ratio_count == len(intervals) and ratio_count > 0:
                ratio_str = _C.wrap(f"{f'{ratio_count}/{len(intervals)}':<9}", BRIGHT_GREEN)
            elif ratio_count > 0:
                ratio_str = _C.wrap(f"{f'{ratio_count}/{len(intervals)}':<9}", YELLOW)
            else:
                ratio_str = _C.wrap(f"{'0':<9}", DIM)

            is_sel = (i == selected_idx)
            if is_sel and sys.stdout.isatty():
                pointer = _C.wrap("❯", BRIGHT_CYAN, BOLD)
                sym_cell = _C.wrap(f"{sym:<12}", BG_SELECT, WHITE, BOLD)
                mkt_cell = _C.wrap(f"{market:<9}", BG_SELECT, WHITE)
                prc_cell = _C.wrap(f"{latest_price:<13}", BG_SELECT, WHITE, BOLD)
            else:
                pointer = " "
                sym_cell = f"{BRIGHT_CYAN}{BOLD}{sym:<12}{RESET}"
                mkt_cell = f"{market_color}{market:<9}{RESET}"
                prc_cell = f"{WHITE}{latest_price:<13}{RESET}"

            print(
                f"  {pointer} {DIM}{idx:<3}{RESET} {sym_cell} {mkt_cell} "
                f"{prc_cell} {tf_str} "
                f"{ratio_str} {upd_str}{eol}"
            )

        # Add Coin(s) action row at the bottom of the table
        add_is_sel = (selected_idx == len(symbols))
        if add_is_sel and sys.stdout.isatty():
            add_ptr = _C.wrap("❯", BRIGHT_CYAN, BOLD)
            add_lbl = _C.wrap(" + Add Coin(s) ", BG_SELECT, WHITE, BOLD)
        else:
            add_ptr = " "
            add_lbl = _C.wrap("+ Add Coin(s)", BRIGHT_GREEN, BOLD)
        print(f"  {add_ptr}     {add_lbl}  {DIM}(or press 'a'){RESET}{eol}")
        return symbols

    def _format_indicator_summary(self, candles: Sequence[Dict[str, Any]]) -> str:
        ind = compute_indicators(candles)
        parts: List[str] = []
        rsi = ind.get("rsi14")
        if rsi is not None:
            r_col = BRIGHT_RED if rsi >= 70.0 else (BRIGHT_GREEN if rsi <= 30.0 else WHITE)
            parts.append(f"RSI14:{_C.wrap(f'{rsi:.1f}', r_col)}")
        else:
            parts.append(f"RSI14:{DIM}-{RESET}")

        ema20 = ind.get("ema20")
        ema50 = ind.get("ema50")
        if ema20 is not None and ema50 is not None:
            trend_col = BRIGHT_GREEN if ema20 >= ema50 else BRIGHT_RED
            trend_sym = "▲" if ema20 >= ema50 else "▼"
            parts.append(f"EMA20/50:{_C.wrap(f'{ema20:g}/{ema50:g} {trend_sym}', trend_col)}")
        elif ema20 is not None:
            parts.append(f"EMA20:{WHITE}{ema20:g}{RESET}")

        atr = ind.get("atr14")
        atr_pct = ind.get("atr_pct")
        if atr is not None and atr_pct is not None:
            parts.append(f"ATR14:{WHITE}{atr:g}{RESET}{DIM}({atr_pct:.2f}%){RESET}")
        return f"  {DIM}•{RESET}  ".join(parts)

    def _coin_info_lines(self, sym: str) -> List[str]:
        params = self._sync_params()
        market = params["market"]
        intervals = params["intervals"]
        now_ms = int(time.time() * 1000)

        cached_tfs: List[str] = []
        ratio_tfs: List[str] = []
        latest_price = "-"
        latest_upd_ms = 0
        preferred_iv = "1h" if "1h" in intervals else (intervals[0] if intervals else "1h")
        fixed_candle: Optional[Dict[str, Any]] = None
        fixed_iv = preferred_iv
        fallback_candle: Optional[Dict[str, Any]] = None
        fallback_iv = "-"
        ind_candles: List[Dict[str, Any]] = []
        d_live = None if self.bg.running else read_daemon_live_status(self.cache_dir)
        d_ticks = (d_live or {}).get("live_ticks", {})

        for iv in intervals:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=self.cache_dir)
            live = (
                self.bg.get_live_tick(market, sym, iv)
                if self.bg.running
                else d_ticks.get(f"{market}:{sym}:{iv}")
            )
            if cached and cached.get("candles"):
                cached_tfs.append(iv)
                if iv == preferred_iv or not ind_candles:
                    ind_candles = list(cached["candles"])
                meta = cached.get("meta", {})
                upd_ms = int(meta.get("fetched_at_ms") or meta.get("updated_at_ms") or 0)
                c_last = dict(cached["candles"][-1])
                if live and int(live.get("updated_at_ms") or 0) >= upd_ms:
                    upd_ms = int(live["updated_at_ms"])
                    if live.get("close") is not None:
                        px = float(live["close"])
                        c_last["close"] = px
                        c_last["high"] = max(float(c_last["high"]), px)
                        c_last["low"] = min(float(c_last["low"]), px)
                if iv == preferred_iv:
                    fixed_candle = c_last
                    fixed_iv = iv
                if fallback_candle is None:
                    fallback_candle = c_last
                    fallback_iv = iv
                if upd_ms >= latest_upd_ms:
                    latest_upd_ms = upd_ms
                    latest_price = str(c_last.get("close", meta.get("latest_close", "-")))
            elif live:
                cached_tfs.append(iv)
                upd_ms = int(live.get("updated_at_ms") or 0)
                if upd_ms >= latest_upd_ms:
                    latest_upd_ms = upd_ms
                    latest_price = str(live.get("close", "-"))

            if sym != "BTCUSDT":
                rc = read_cached_ratio_ohlcv(sym, "BTCUSDT", iv, market=market, cache_dir=self.cache_dir)
                if rc and rc.get("candles"):
                    ratio_tfs.append(iv)

        if latest_upd_ms:
            age_s = max(0, (now_ms - latest_upd_ms) // 1000)
            age_col = BRIGHT_GREEN if age_s < 120 else (YELLOW if age_s < 3600 else RED)
            upd_str = f"{ms_to_local(latest_upd_ms)} {age_col}({age_s}s ago){RESET}"
        else:
            upd_str = f"{RED}not cached{RESET}"

        show_candle = fixed_candle if fixed_candle is not None else fallback_candle
        show_iv = fixed_iv if fixed_candle is not None else fallback_iv
        candle_str = f"{DIM}-{RESET}"
        if show_candle is not None:
            o = float(show_candle["open"])
            h = float(show_candle["high"])
            l = float(show_candle["low"])
            c = float(show_candle["close"])
            chg = ((c - o) / o * 100.0) if o else 0.0
            c_col = BRIGHT_GREEN if c >= o else BRIGHT_RED
            candle_str = (
                f"{DIM}({show_iv}){RESET} "
                f"O:{WHITE}{o:g}{RESET} H:{WHITE}{h:g}{RESET} L:{WHITE}{l:g}{RESET} "
                f"C:{c_col}{c:g} ({chg:+.2f}%){RESET}"
            )

        tf_str = _C.wrap(f"{len(cached_tfs)}/{len(intervals)}", BRIGHT_GREEN if len(cached_tfs) == len(intervals) and cached_tfs else YELLOW)
        ratio_part = ""
        if sym != "BTCUSDT":
            r_col = BRIGHT_GREEN if len(ratio_tfs) == len(intervals) and ratio_tfs else (YELLOW if ratio_tfs else DIM)
            ratio_part = f"  {DIM}•{RESET}  {DIM}BTC Pair:{RESET} {_C.wrap(f'{len(ratio_tfs)}/{len(intervals)}', r_col)}"

        ind_line = self._format_indicator_summary(ind_candles) if ind_candles else f"{DIM}-{RESET}"
        sec_title = f"{sym} Overview"
        bar = "─" * max(2, 65 - len(sec_title))
        return [
            f"  {BRIGHT_CYAN}{BOLD}┌─ {sec_title} {bar}{RESET}",
            f"    {DIM}Price  :{RESET} {WHITE}{BOLD}{latest_price}{RESET}  {DIM}•{RESET}  {DIM}Updated:{RESET} {upd_str}",
            f"    {DIM}Latest :{RESET} {candle_str}",
            f"    {DIM}Signal :{RESET} {DIM}({show_iv}){RESET} {ind_line}",
            f"    {DIM}Cached :{RESET} {tf_str} {DIM}TFs{RESET}{ratio_part}",
            f"  {DIM}└{'─' * 68}{RESET}",
        ]

    def _build_coin_detail_items(self, sym: str) -> List[Tuple[str, str, str]]:
        params = self._sync_params()
        market = params["market"]
        pair_hint = f"{sym} or {sym.replace('USDT', '')}/BTC" if sym != "BTCUSDT" else sym
        items: List[Tuple[str, str, str]] = [
            ("inspect", "Inspect Candles", f"View colored {pair_hint} candles"),
            ("remove_one", f"Remove {sym}", f"Remove {sym} from watchlist"),
            ("back", "Back", "Return to Watchlist"),
        ]
        return items

    def _render_colored_candles(
        self,
        result: Dict[str, Any],
        full_candles: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        meta = result.get("meta", {})
        candles = result.get("candles", [])
        pct = float(meta.get("period_change_pct", 0.0) or 0.0)
        pct_col = BRIGHT_GREEN if pct >= 0 else BRIGHT_RED
        print(
            f"\n  {BRIGHT_CYAN}{BOLD}{meta.get('symbol', '-')}{RESET}  {DIM}|{RESET}  "
            f"{WHITE}{str(meta.get('market', '')).upper()}{RESET}  {DIM}|{RESET}  "
            f"{YELLOW}{meta.get('interval', '-')}{RESET}  {DIM}|{RESET}  "
            f"Candles: {BRIGHT_CYAN}{meta.get('count', len(candles))}{RESET}  {DIM}|{RESET}  "
            f"Last: {WHITE}{BOLD}{meta.get('latest_close', 'N/A')}{RESET} "
            f"{pct_col}({pct:+.2f}%){RESET}"
        )
        ind_src = full_candles if full_candles is not None else candles
        if ind_src:
            print(f"  {DIM}Signals:{RESET} {self._format_indicator_summary(ind_src)}")
        print(
            f"  {DIM}{'─' * 88}{RESET}\n"
            f"  {BOLD}{'DATETIME (LOCAL)':<21} {'OPEN':>11} {'HIGH':>11} {'LOW':>11} "
            f"{'CLOSE':>11} {'CHG%':>8} {'VOLUME':>12} {'CLS':>4}{RESET}\n"
            f"  {DIM}{'─' * 88}{RESET}"
        )
        for c in candles:
            o = float(c["open"])
            h = float(c["high"])
            l = float(c["low"])
            cl = float(c["close"])
            vol = float(c["volume"])
            chg = ((cl - o) / o * 100.0) if o else 0.0
            row_col = BRIGHT_GREEN if cl >= o else BRIGHT_RED
            dt_str = ms_to_local(int(c["timestamp"])) if c.get("timestamp") else str(c.get("datetime_utc", ""))
            cls_str = "Y" if c.get("is_closed") else "N"
            print(
                f"  {row_col}{dt_str:<21} "
                f"{o:>11.6g} {h:>11.6g} {l:>11.6g} {cl:>11.6g} "
                f"{chg:>+7.2f}% {vol:>12.4f} {cls_str:>4}{RESET}"
            )

    def _action_coin_inspect(self, sym: str) -> Optional[str]:
        params = self._sync_params()
        market = params["market"]
        mode = "usdt"
        if sym != "BTCUSDT":
            base = sym[:-4] if sym.endswith("USDT") else sym
            p_choice = self._select_menu(
                f"Home  ›  Watchlist  ›  {sym} ({market})  ›  Inspect Candles",
                [
                    ("usdt", sym, f"Inspect {sym} ({market}) candles"),
                    ("btc", f"{base}/BTC ({sym}/BTCUSDT)", f"Inspect synthetic {sym}/BTCUSDT ratio candles"),
                    ("back", "Back", ""),
                ],
                allow_back=True,
            )
            if p_choice == "__EXIT__":
                return "__EXIT__"
            if p_choice is None or p_choice == "back":
                return None
            mode = p_choice

        label = sym if mode == "usdt" else f"{sym}/BTCUSDT"
        iv = self._pick_interval(f"Home  ›  Watchlist  ›  {label} ({market})  ›  Inspect")
        if not iv:
            return None

        _clear_screen()
        self._render_status_header(f"Home  ›  Watchlist  ›  {label} ({market})  ›  {iv}")
        try:
            if mode == "btc":
                res = fetch_ratio_ohlcv(
                    numerator=sym,
                    denominator="BTCUSDT",
                    interval=iv,
                    limit=20,
                    market=market,
                    timeout=self.timeout,
                    proxy=self.proxy,
                    cache_dir=self.cache_dir,
                    cache_limit=self.cache_limit,
                    from_cache=True,
                    no_cache=False,
                )
            else:
                res = _get_ohlcv_smart(
                    symbol=sym,
                    interval=iv,
                    limit=20,
                    market=market,
                    start_time=None,
                    end_time=None,
                    timeout=self.timeout,
                    proxy=self.proxy,
                    cache_dir=self.cache_dir,
                    cache_limit=self.cache_limit,
                    from_cache=True,
                    no_cache=False,
                    max_age_sec=None,
                )
            full_cached = (
                read_cached_ratio_ohlcv(sym, "BTCUSDT", iv, market=market, cache_dir=self.cache_dir)
                if mode == "btc"
                else read_cached_ohlcv(sym, iv, market=market, cache_dir=self.cache_dir)
            )
            self._render_colored_candles(res, full_candles=(full_cached or {}).get("candles"))
        except Exception as exc:
            print(f"\n  {RED}[ERROR] {exc}{RESET}")
        _pause()
        return None

    def _submenu_coin_detail(self, sym: str) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            market = params["market"]
            intervals = params["intervals"]
            items = self._build_coin_detail_items(sym)
            choice = self._select_menu(
                f"Home  ›  Watchlist  ›  {sym} ({market})",
                lambda: self._build_coin_detail_items(sym),
                allow_back=True,
                initial_index=last,
                info_builder=lambda: self._coin_info_lines(sym),
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "inspect":
                res = self._action_coin_inspect(sym)
                if res == "__EXIT__":
                    return "__EXIT__"

            elif choice == "remove_one":
                confirm = self._select_menu(
                    f"Home  ›  Watchlist  ›  {sym} ({market})  ›  Remove",
                    [
                        ("no", "No, Keep Coin", f"Cancel and return to {sym}"),
                        ("yes", f"Yes, Remove {sym}", f"Remove {sym} from watchlist"),
                    ],
                    allow_back=True,
                )
                if confirm == "__EXIT__":
                    return "__EXIT__"
                if confirm != "yes":
                    continue
                with self._state_lock:
                    if sym in self.state["symbols"]:
                        self.state["symbols"].remove(sym)
                        self._save()
                sym_dir = Path(self.cache_dir) / market / sym
                if sym_dir.exists():
                    del_choice = self._select_menu(
                        f"Home  ›  Watchlist  ›  {sym} ({market})  ›  Delete Cache",
                        [
                            ("no", "No, Keep Cache Files", f"Removed {sym} from watchlist, keep {sym_dir}"),
                            ("yes", "Yes, Delete Cache Files", f"Delete cached JSON files at {sym_dir}"),
                        ],
                        allow_back=True,
                        info_builder=lambda: [
                            f"  {BRIGHT_GREEN}Removed from watchlist:{RESET} {BOLD}{sym}{RESET}"
                        ],
                    )
                    if del_choice == "__EXIT__":
                        return "__EXIT__"
                    if del_choice == "yes":
                        shutil.rmtree(sym_dir, ignore_errors=True)
                        _clear_screen()
                        self._render_status_header(f"Home  ›  Watchlist  ›  {sym} ({market})  ›  Removed")
                        print(f"\n  {BRIGHT_GREEN}Removed from watchlist:{RESET} {BOLD}{sym}{RESET}")
                        print(f"  {GREEN}Deleted cache:{RESET} {sym_dir}")
                        _pause()
                else:
                    _clear_screen()
                    self._render_status_header(f"Home  ›  Watchlist  ›  {sym} ({market})  ›  Removed")
                    print(f"\n  {BRIGHT_GREEN}Removed from watchlist:{RESET} {BOLD}{sym}{RESET}")
                    _pause()
                return None

    def _view_watchlist(self) -> None:
        if not sys.stdin.isatty():
            while True:
                _clear_screen()
                symbols = self._render_watchlist_table(selected_idx=0)
                try:
                    raw = input("\nSelect coin # (or 'a' add, 'b' back): ").strip()
                except (KeyboardInterrupt, EOFError):
                    return
                if not raw or raw.lower() in ("b", "back", "q", "quit"):
                    return
                if raw.lower() in ("a", "add", "+"):
                    self._action_add_coins()
                    continue
                if raw.isdigit():
                    n = int(raw) - 1
                    if 0 <= n < len(symbols):
                        res = self._submenu_coin_detail(symbols[n])
                        if res == "__EXIT__":
                            return
            return

        selected_idx = 0
        _clear_screen()
        last_term_size: Optional[Tuple[int, int]] = None
        with _TtyNoEcho() as tty_guard:
            while True:
                live_mode, live_sec = self._ui_refresh_config()
                if live_mode == "ws":
                    self._drain_ui_wake()
                last_term_size = self._begin_live_frame(last_term_size)
                symbols = self._render_watchlist_table(selected_idx=selected_idx)
                total_rows = len(symbols) + 1  # coins + "+ Add Coin(s)" row
                selected_idx = max(0, min(selected_idx, total_rows - 1))
                prefix = self._refresh_hint_prefix(live_mode, live_sec)
                hint = f"{prefix}↑/↓ Select  •  Enter Open  •  a Add Coin  •  1-9 Quick Pick  •  Esc/b Back"
                self._end_live_frame(f"  {DIM}{hint}{RESET}")
                try:
                    key = self._wait_live_key(live_mode, live_sec, keep_tty_mode=True)
                except (KeyboardInterrupt, EOFError):
                    break
                if key is None or key in ("r", "R"):
                    continue
                if key in ("UP", "k", "K"):
                    selected_idx = (selected_idx - 1) % total_rows
                elif key in ("DOWN", "j", "J"):
                    selected_idx = (selected_idx + 1) % total_rows
                elif key in ("a", "A", "+"):
                    tty_guard.restore()
                    self._action_add_coins()
                    tty_guard.enable()
                    _clear_screen()
                elif key == "ENTER":
                    tty_guard.restore()
                    if selected_idx == len(symbols):
                        self._action_add_coins()
                    else:
                        res = self._submenu_coin_detail(symbols[selected_idx])
                        if res == "__EXIT__":
                            break
                    tty_guard.enable()
                    _clear_screen()
                elif key.isdigit() and key != "0" and symbols:
                    n = int(key) - 1
                    if 0 <= n < len(symbols):
                        selected_idx = n
                        tty_guard.restore()
                        res = self._submenu_coin_detail(symbols[selected_idx])
                        if res == "__EXIT__":
                            break
                        tty_guard.enable()
                        _clear_screen()
                elif key in ("ESC", "LEFT", "BACKSPACE", "b", "B", "q", "Q"):
                    break

    def _action_add_coins(self) -> None:
        _clear_screen()
        self._render_status_header("Home  ›  Watchlist  ›  Add Coin(s)")
        print(f"\n  {DIM}Enter one or more symbols separated by space or comma (e.g. SOL, ETH, AVAX).{RESET}")
        print(f"  {DIM}Leave empty to cancel.{RESET}\n")
        try:
            raw = input(f"  {BRIGHT_CYAN}Symbol(s) to add:{RESET} ").strip()
        except (KeyboardInterrupt, EOFError):
            return
        if not raw:
            return

        new_syms: List[str] = []
        for part in raw.replace(",", " ").split():
            p = part.strip()
            if p:
                new_syms.append(normalize_symbol(p))

        added: List[str] = []
        already: List[str] = []
        with self._state_lock:
            for sym in new_syms:
                if sym in self.state["symbols"]:
                    already.append(sym)
                else:
                    self.state["symbols"].append(sym)
                    added.append(sym)
            if added:
                self._save()

        if already:
            print(f"\n  {YELLOW}Already in watchlist:{RESET} {', '.join(already)}")
        if not added:
            _pause()
            return

        print(f"\n  {BRIGHT_GREEN}Added:{RESET} {', '.join(added)}")
        params = self._sync_params()
        print(f"  {CYAN}Syncing ({params['market']})...{RESET}")
        try:
            summary = sync_watchlist(
                symbols=added,
                intervals=params["intervals"],
                market=params["market"],
                cache_ratio=params["cache_ratio"],
                cache_dir=self.cache_dir,
                cache_limit=self.cache_limit,
                timeout=self.timeout,
                proxy=self.proxy,
            )
            print(f"  {GREEN}{_format_watch_line(summary)}{RESET}")
            for err in summary["errors"]:
                print(f"  {RED}[WARN] {err['symbol']} {err['interval']}: {err['error']}{RESET}")
        except Exception as exc:
            print(f"  {YELLOW}[WARN] Added to watchlist, but initial sync failed: {exc}{RESET}")
        _pause()

    def _bg_status_lines(self) -> List[str]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        if d_status["running"] and d_live and isinstance(d_live.get("ws"), dict):
            st = d_live["ws"]
        else:
            st = self.bg.status_dict()
        params = self._sync_params()
        state_txt = (
            _C.wrap("WS LIVE", BRIGHT_GREEN, BOLD)
            if (st.get("running") and st.get("connected"))
            else (_C.wrap("CONNECTING", BRIGHT_YELLOW, BOLD) if st.get("running") else _C.wrap("STOPPED", YELLOW))
        )
        sync_full = utc_iso_to_local(st.get("last_sync_utc"))
        sync_short = sync_full[11:] if len(sync_full) >= 19 else sync_full

        mkt = params["market"]
        mkt_txt = _C.wrap(mkt.upper(), BRIGHT_GREEN if mkt == "futures" else BRIGHT_CYAN, BOLD)
        tf_txt = _C.wrap(",".join(params["intervals"]), YELLOW)
        coins_txt = _C.wrap(str(len(params["symbols"])), BRIGHT_CYAN, BOLD)
        has_btc = "BTCUSDT" in params["symbols"]
        if params["cache_ratio"]:
            ratio_txt = _C.wrap("ON", BRIGHT_GREEN, BOLD)
        elif not has_btc:
            ratio_txt = _C.wrap("OFF (no BTC)", DIM)
        else:
            ratio_txt = _C.wrap("OFF", RED)

        rf_mode, rf_sec = self._ui_refresh_config()
        if rf_mode == "ws":
            rf_txt = _C.wrap("WS", BRIGHT_GREEN, BOLD)
        elif rf_mode == "manual":
            rf_txt = _C.wrap("Manual", YELLOW)
        else:
            rf_txt = _C.wrap(f"{rf_sec:g}s", BRIGHT_CYAN, BOLD)

        if d_status["running"] and d_live and d_live.get("uptime_sec") is not None:
            cli_uptime = _format_duration(float(d_live["uptime_sec"]))
        else:
            cli_uptime = _format_duration(time.monotonic() - self._started_at)
        ws_uptime = _format_duration(st.get("ws_uptime_sec"))

        api_port = int(params.get("api_port", 8080))
        if d_status["running"] and d_live is not None:
            api_is_on = bool(d_live.get("api_running", False))
            shown_port = int(d_live.get("api_port", api_port))
        else:
            api_is_on = self.api_server.running
            shown_port = self.api_server.port if api_is_on else api_port

        if api_is_on:
            api_txt = _C.wrap(f"ON :{shown_port}", BRIGHT_GREEN, BOLD)
        else:
            api_txt = _C.wrap(f"OFF (:{shown_port})", RED)

        mcp_port = int(params.get("mcp_port", DEFAULT_MCP_PORT))
        if d_status["running"] and d_live is not None:
            mcp_is_on = bool(d_live.get("mcp_running", False))
            shown_mcp_port = int(d_live.get("mcp_port", mcp_port))
        else:
            mcp_is_on = self.mcp_server.running
            shown_mcp_port = self.mcp_server.port if mcp_is_on else mcp_port
        mcp_txt = _C.wrap(f"ON :{shown_mcp_port}", BRIGHT_GREEN, BOLD) if mcp_is_on else _C.wrap(f"OFF (:{shown_mcp_port})", RED)

        d_status = get_daemon_status(self.cache_dir)
        daemon_mode = bool(self.state.get("daemon_mode", False))
        if daemon_mode and d_status["running"]:
            d_pid = d_status["pid"]
            daemon_txt = _C.wrap(f"ON (PID {d_pid})", BRIGHT_GREEN, BOLD)
        elif daemon_mode:
            daemon_txt = _C.wrap("ON", BRIGHT_GREEN, BOLD)
        else:
            daemon_txt = _C.wrap("OFF", DIM)

        conn_line = (
            f"    {DIM}Conn  :{RESET} {state_txt} {DIM}({ws_uptime}){RESET} {DIM}•{RESET} "
            f"{DIM}Msgs:{RESET} {BRIGHT_CYAN}{st.get('messages', 0)}{RESET} {DIM}•{RESET} "
            f"{DIM}Flushes:{RESET} {BRIGHT_CYAN}{st['cycles']}{RESET} {DIM}•{RESET} "
            f"{DIM}Sync:{RESET} {WHITE}{sync_short}{RESET}"
        )
        server_line = (
            f"    {DIM}Server:{RESET} {DIM}API:{RESET} {api_txt} {DIM}•{RESET} "
            f"{DIM}MCP:{RESET} {mcp_txt} {DIM}•{RESET} "
            f"{DIM}Daemon:{RESET} {daemon_txt}"
        )
        cfg_line = (
            f"    {DIM}Config:{RESET} {mkt_txt} {DIM}•{RESET} "
            f"{tf_txt} {DIM}•{RESET} "
            f"{coins_txt} {DIM}coins{RESET} {DIM}•{RESET} "
            f"{DIM}BTC Pair:{RESET} {ratio_txt} {DIM}•{RESET} "
            f"{DIM}Refresh:{RESET} {rf_txt}"
        )
        if self.proxy:
            cfg_line += f" {DIM}•{RESET} {DIM}Proxy:{RESET} {BRIGHT_CYAN}{self.proxy}{RESET}"

        border_w = self._box_inner_width() + 4
        sec_title = "Status"
        header_plain = f"{sec_title} • Uptime {cli_uptime}"
        bar = "─" * max(2, border_w - 5 - len(header_plain))
        lines = [
            (
                f"  {BRIGHT_CYAN}{BOLD}┌─ {sec_title}{RESET} "
                f"{DIM}•{RESET} {DIM}Uptime{RESET} {WHITE}{cli_uptime}{RESET} "
                f"{BRIGHT_CYAN}{BOLD}{bar}{RESET}"
            ),
            conn_line,
            server_line,
            cfg_line,
        ]
        if st.get("last_error"):
            err_msg = str(st["last_error"])
            max_err = max(40, border_w - 14)
            if len(err_msg) > max_err:
                err_msg = err_msg[: max_err - 3] + "..."
            lines.append(f"    {BRIGHT_RED}Error :{RESET} {RED}{err_msg}{RESET}")
        lines.append(f"  {DIM}└{'─' * (border_w - 2)}{RESET}")
        return lines

    # --- Submenus ---

    def _submenu_ui_refresh(self) -> Optional[str]:
        while True:
            cur_mode, cur_sec = self._ui_refresh_config()

            def _mark(active: bool, text: str) -> str:
                return f"{text} [ACTIVE]" if active else text

            items = [
                (
                    "ws",
                    _mark(cur_mode == "ws", "Live (Every WS Message)"),
                    "Redraw immediately on WS message (1s fallback if disconnected)",
                ),
                (
                    "timer:0.5",
                    _mark(cur_mode == "timer" and abs(cur_sec - 0.5) < 1e-6, "Timer: 0.5s (Fast)"),
                    "Refresh screen every 0.5 seconds",
                ),
                (
                    "timer:1",
                    _mark(cur_mode == "timer" and abs(cur_sec - 1.0) < 1e-6, "Timer: 1s (Default)"),
                    "Refresh screen every 1 second",
                ),
                (
                    "timer:2",
                    _mark(cur_mode == "timer" and abs(cur_sec - 2.0) < 1e-6, "Timer: 2s"),
                    "Refresh screen every 2 seconds",
                ),
                (
                    "timer:5",
                    _mark(cur_mode == "timer" and abs(cur_sec - 5.0) < 1e-6, "Timer: 5s"),
                    "Refresh screen every 5 seconds",
                ),
                (
                    "timer:custom",
                    _mark(
                        cur_mode == "timer" and all(abs(cur_sec - p) >= 1e-6 for p in (0.5, 1.0, 2.0, 5.0)),
                        "Timer: Custom...",
                    ),
                    "Enter custom interval in seconds (0.1 - 3600)",
                ),
                (
                    "manual",
                    _mark(cur_mode == "manual", "Manual (Keypress Only)"),
                    "No auto-refresh; press 'r' or navigate to refresh",
                ),
                ("back", "Back", "Return to Settings"),
            ]

            initial_idx = 0
            if cur_mode == "ws":
                initial_idx = 0
            elif cur_mode == "manual":
                initial_idx = 6
            elif abs(cur_sec - 0.5) < 1e-6:
                initial_idx = 1
            elif abs(cur_sec - 1.0) < 1e-6:
                initial_idx = 2
            elif abs(cur_sec - 2.0) < 1e-6:
                initial_idx = 3
            elif abs(cur_sec - 5.0) < 1e-6:
                initial_idx = 4
            else:
                initial_idx = 5

            choice = self._select_menu(
                "Home  ›  Settings  ›  Screen Refresh",
                items,
                allow_back=True,
                initial_index=initial_idx,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None

            if choice == "ws":
                with self._state_lock:
                    self.state["ui_refresh_mode"] = "ws"
                    self._save()
                return None
            if choice == "manual":
                with self._state_lock:
                    self.state["ui_refresh_mode"] = "manual"
                    self._save()
                return None
            if choice == "timer:custom":
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Screen Refresh  ›  Custom Timer")
                print(f"\n  {DIM}Current: {self._format_refresh_label()}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}Interval in seconds (0.1 - 3600, e.g. 0.25 or 3):{RESET} ").strip()
                    if raw:
                        val = float(raw)
                        if not (0.1 <= val <= 3600.0):
                            raise ValueError("Interval must be between 0.1 and 3600 seconds.")
                        with self._state_lock:
                            self.state["ui_refresh_mode"] = "timer"
                            self.state["ui_refresh_sec"] = val
                            self._save()
                        print(f"  {GREEN}Updated refresh timer:{RESET} {val:g}s")
                        _pause()
                        return None
                except (KeyboardInterrupt, EOFError):
                    pass
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()
            elif choice.startswith("timer:"):
                val = float(choice.split(":", 1)[1])
                with self._state_lock:
                    self.state["ui_refresh_mode"] = "timer"
                    self.state["ui_refresh_sec"] = val
                    self._save()
                return None

    def _build_settings_root_items(self) -> List[Tuple[str, str, str]]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        ws_on = bool((d_live or {}).get("ws", {}).get("running", False)) if d_status["running"] else self.bg.running
        params = self._sync_params()
        ws_txt = _C.wrap("LIVE", BRIGHT_GREEN, BOLD) if ws_on else _C.wrap("OFF", RED)

        api_port = int(self.state.get("api_port", 8080))
        if d_status["running"]:
            api_on = bool((d_live or {}).get("api_running", self.state.get("api_enabled", False)))
            shown_port = int((d_live or {}).get("api_port", api_port))
        else:
            api_on = self.api_server.running
            shown_port = self.api_server.port if api_on else api_port
        api_txt = _C.wrap(f"ON :{shown_port}", BRIGHT_GREEN, BOLD) if api_on else _C.wrap(f"OFF (:{shown_port})", RED)

        mcp_port = int(self.state.get("mcp_port", DEFAULT_MCP_PORT))
        if d_status["running"]:
            mcp_on = bool((d_live or {}).get("mcp_running", self.state.get("mcp_enabled", False)))
            shown_mcp_port = int((d_live or {}).get("mcp_port", mcp_port))
        else:
            mcp_on = self.mcp_server.running
            shown_mcp_port = self.mcp_server.port if mcp_on else mcp_port
        mcp_txt = _C.wrap(f"ON :{shown_mcp_port}", BRIGHT_GREEN, BOLD) if mcp_on else _C.wrap(f"OFF (:{shown_mcp_port})", RED)

        rf_mode, rf_sec = self._ui_refresh_config()
        rf_txt = "WS" if rf_mode == "ws" else ("Manual" if rf_mode == "manual" else f"{rf_sec:g}s")
        cur_limit = int(self.state.get("cache_limit", self.cache_limit))
        lim_txt = "Unlimited" if cur_limit <= 0 else str(cur_limit)

        return [
            ("connection", f"Connection  ({ws_txt})", f"{params['market']} • {','.join(params['intervals'])} • WebSocket, proxy"),
            ("local_api", f"Local API   ({api_txt})", "Start/stop local REST API server & configure port"),
            ("mcp_server", f"MCP Server  ({mcp_txt})", "Start/stop local MCP HTTP server & configure port"),
            ("general", "General", f"Refresh ({rf_txt}) • Limit ({lim_txt}) • Cache storage, BTC pair, status"),
            ("back", "Back", "Return to Main Menu"),
        ]

    def _build_connection_settings_items(self) -> List[Tuple[str, str, str]]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None

        ws_on = bool((d_live or {}).get("ws", {}).get("running", False)) if d_status["running"] else self.bg.running
        bg_label = "Disconnect WebSocket" if ws_on else "Connect WebSocket"
        bg_hint = (
            "Pause WebSocket stream in background daemon"
            if d_status["running"] and ws_on
            else ("Stop WebSocket background stream" if ws_on else "Stream live klines via Binance WebSocket")
        )
        with self._state_lock:
            auto_start = bool(self.state.get("auto_start_bg", False))
        params = self._sync_params()
        auto_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if auto_start else _C.wrap("OFF", RED)
        mkt = params["market"]
        mkt_val = _C.wrap(mkt, BRIGHT_GREEN if mkt == "futures" else BRIGHT_CYAN, BOLD)
        tf_val = _C.wrap(",".join(params["intervals"]), YELLOW)
        proxy_val = _C.wrap(self.proxy, BRIGHT_CYAN) if self.proxy else _C.wrap("(none)", DIM)
        return [
            ("bg_toggle", bg_label, bg_hint),
            ("auto_start", f"Auto-Start on Launch: {auto_val}", "Start WebSocket sync automatically when CLI opens"),
            ("market", f"Market: {mkt_val}", "Switch between futures and spot"),
            ("intervals", f"Timeframes: {tf_val}", "Edit tracked timeframes"),
            ("proxy", f"HTTP Proxy: {proxy_val}", "Set or clear HTTP/HTTPS proxy"),
            ("back", "Back", "Return to Settings"),
        ]

    def _build_service_settings_items(
        self,
        *,
        label: str,
        enabled_key: str,
        port_key: str,
        default_port: int,
        live_running_key: str,
        live_port_key: str,
        mgr: Any,
        url_suffix: str = "",
    ) -> List[Tuple[str, str, str]]:
        d_status = get_daemon_status(self.cache_dir)
        d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
        with self._state_lock:
            port = int(self.state.get(port_key, default_port))
        if d_status["running"]:
            running = bool((d_live or {}).get(live_running_key, self.state.get(enabled_key, False)))
            shown_port = int((d_live or {}).get(live_port_key, port))
        else:
            running = mgr.running
            shown_port = mgr.port if running else port
        state_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if running else _C.wrap("OFF", RED)
        hint = (
            f"Listening on http://127.0.0.1:{shown_port}{url_suffix} (Enter to stop)"
            if running
            else f"Start {label} on http://127.0.0.1:{port}{url_suffix}"
        )
        return [
            ("toggle", f"{label}: {state_val}", hint),
            ("port", f"{label} Port: {_C.wrap(str(port), BRIGHT_CYAN, BOLD)}", f"Change {label} port (1-65535)"),
            ("back", "Back", "Return to Settings"),
        ]

    def _submenu_service_settings(
        self,
        *,
        breadcrumb: str,
        label: str,
        enabled_key: str,
        port_key: str,
        default_port: int,
        live_running_key: str,
        live_port_key: str,
        mgr: Any,
        url_suffix: str = "",
    ) -> Optional[str]:
        last = 0
        build_fn = lambda: self._build_service_settings_items(
            label=label,
            enabled_key=enabled_key,
            port_key=port_key,
            default_port=default_port,
            live_running_key=live_running_key,
            live_port_key=live_port_key,
            mgr=mgr,
            url_suffix=url_suffix,
        )
        while True:
            items = build_fn()
            choice = self._select_menu(
                breadcrumb,
                build_fn,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "toggle":
                d_status = get_daemon_status(self.cache_dir)
                d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
                cur_on = (
                    bool((d_live or {}).get(live_running_key, False))
                    if d_status["running"]
                    else bool(self.state.get(enabled_key, False))
                )
                with self._state_lock:
                    new_en = not cur_on
                    self.state[enabled_key] = new_en
                    if not d_status["running"] and new_en:
                        self.state["ws_enabled"] = bool(self.state.get("auto_start_bg", False))
                    self._save()
                if new_en and not d_status["running"]:
                    self._ensure_daemon_running()
            elif choice == "port":
                with self._state_lock:
                    cur_port = int(self.state.get(port_key, default_port))
                _clear_screen()
                self._render_status_header(f"{breadcrumb}  ›  Port")
                print(f"\n  {DIM}Current port: {cur_port}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}New port (1-65535):{RESET} ").strip()
                    if raw:
                        new_port = int(raw)
                        if not (1 <= new_port <= 65535):
                            raise ValueError("Port must be between 1 and 65535.")
                        with self._state_lock:
                            self.state[port_key] = new_port
                            self._save()
                        d_status = get_daemon_status(self.cache_dir)
                        if d_status["running"]:
                            print(f"  {GREEN}{label} port saved ({new_port}); background service will apply it.{RESET}")
                        elif mgr.running:
                            ok = mgr.restart(new_port)
                            if not ok:
                                print(f"  {RED}[WARN] Saved port {new_port}, but restart failed: {mgr.last_error}{RESET}")
                            else:
                                print(f"  {GREEN}{label} restarted on 127.0.0.1:{new_port}{url_suffix}{RESET}")
                        else:
                            print(f"  {GREEN}{label} port set to {new_port}.{RESET}")
                        _pause()
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()

    def _submenu_settings_local_api(self) -> Optional[str]:
        return self._submenu_service_settings(
            breadcrumb="Home  ›  Settings  ›  Local API",
            label="REST API Server",
            enabled_key="api_enabled",
            port_key="api_port",
            default_port=8080,
            live_running_key="api_running",
            live_port_key="api_port",
            mgr=self.api_server,
        )

    def _submenu_settings_mcp(self) -> Optional[str]:
        return self._submenu_service_settings(
            breadcrumb="Home  ›  Settings  ›  MCP Server",
            label="MCP Server",
            enabled_key="mcp_enabled",
            port_key="mcp_port",
            default_port=DEFAULT_MCP_PORT,
            live_running_key="mcp_running",
            live_port_key="mcp_port",
            mgr=self.mcp_server,
            url_suffix="/mcp",
        )

    def _build_general_settings_items(self) -> List[Tuple[str, str, str]]:
        params = self._sync_params()
        mkt = params["market"]
        rf_mode, rf_sec = self._ui_refresh_config()
        if rf_mode == "ws":
            rf_val = _C.wrap("Live (WS Message)", BRIGHT_GREEN, BOLD)
        elif rf_mode == "manual":
            rf_val = _C.wrap("Manual (Keypress)", YELLOW)
        else:
            rf_val = _C.wrap(f"Timer ({rf_sec:g}s)", BRIGHT_CYAN, BOLD)

        has_btc = "BTCUSDT" in params["symbols"]
        if has_btc:
            ratio_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if params["cache_ratio"] else _C.wrap("OFF", RED)
            ratio_label = f"Cache BTC Pair: {ratio_val}"
            ratio_hint = "Press Enter to toggle"
        else:
            ratio_label = f"Cache BTC Pair: {_C.wrap('OFF', DIM)}"
            ratio_hint = "Requires BTCUSDT in watchlist"

        with self._state_lock:
            show_status = bool(self.state.get("show_home_status", True))
            cur_limit = int(self.state.get("cache_limit", self.cache_limit))
        status_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if show_status else _C.wrap("OFF", RED)
        limit_text = "Unlimited" if cur_limit <= 0 else str(cur_limit)
        limit_val = _C.wrap(limit_text, BRIGHT_CYAN, BOLD)

        stats = get_cache_stats(self.cache_dir, market=mkt, watchlist_symbols=params["symbols"])
        storage_val = _C.wrap(f"{stats['total_files']} files ({format_bytes(stats['total_bytes'])})", BRIGHT_CYAN)
        orphans = stats["orphaned_symbols"]
        storage_hint = (
            f"{len(orphans)} orphaned coin(s) ({format_bytes(stats['orphaned_bytes'])}) — manage or repair gaps"
            if orphans
            else "View disk usage, clean removed coins, or repair cache gaps"
        )
        return [
            ("ui_refresh", f"Screen Refresh: {rf_val}", "Live on WS message, timer interval, or manual"),
            ("cache_limit", f"Candle Limit: {limit_val}", "Max candles cached per timeframe (300 / 500 / 1000 / Unlimited)"),
            ("cache_storage", f"Cache Storage: {storage_val}", storage_hint),
            ("ratio", ratio_label, ratio_hint),
            ("show_status", f"Show Status: {status_val}", "Show compact Status box across screens"),
            ("back", "Back", "Return to Settings"),
        ]

    def _submenu_cache_limit(self) -> Optional[str]:
        with self._state_lock:
            cur = int(self.state.get("cache_limit", self.cache_limit))

        def _mark(val: int, text: str) -> str:
            return f"{text} {_C.wrap('✓', BRIGHT_GREEN, BOLD)}" if cur == val else text

        choice = self._select_menu(
            "Home  ›  Settings  ›  Candle Limit",
            [
                ("300", _mark(300, "300 candles (default)"), "Balanced speed and disk usage"),
                ("500", _mark(500, "500 candles"), "Extended short-term history"),
                ("1000", _mark(1000, "1000 candles"), "Deep history for indicators"),
                ("0", _mark(0, "Unlimited"), "Keep all streamed/synced candles (seeds 300 initially)"),
                ("custom", "Custom...", "Enter a custom positive integer (or 0 for Unlimited)"),
                ("back", "Back", ""),
            ],
            allow_back=True,
        )
        if choice == "__EXIT__":
            return "__EXIT__"
        if choice is None or choice == "back":
            return None

        new_limit: Optional[int] = None
        if choice in ("300", "500", "1000", "0"):
            new_limit = int(choice)
        elif choice == "custom":
            _clear_screen()
            self._render_status_header("Home  ›  Settings  ›  Candle Limit  ›  Custom")
            print(f"\n  {DIM}Current: {'Unlimited' if cur <= 0 else cur}{RESET}")
            try:
                raw = input(f"  {BRIGHT_CYAN}Max candles per timeframe (0 = Unlimited):{RESET} ").strip()
                if raw:
                    val = int(raw)
                    if val < 0:
                        raise ValueError("Limit must be 0 or a positive integer.")
                    new_limit = val
            except Exception as exc:
                print(f"  {RED}[ERROR] {exc}{RESET}")
                _pause()
                return None

        if new_limit is not None:
            with self._state_lock:
                self.cache_limit = new_limit
                self.state["cache_limit"] = new_limit
                self._save()
        return None

    def _submenu_cache_storage(self) -> Optional[str]:
        while True:
            params = self._sync_params()
            market = params["market"]
            symbols = params["symbols"]
            intervals = params["intervals"]
            stats = get_cache_stats(self.cache_dir, market=market, watchlist_symbols=symbols)
            orphans = stats["orphaned_symbols"]
            orphan_hint = (
                f"Remove {len(orphans)} removed coin(s): {', '.join(orphans[:5])}"
                + ("..." if len(orphans) > 5 else "")
                if orphans
                else "No orphaned coins in current market"
            )
            info_lines = [
                f"  {BRIGHT_CYAN}{BOLD}┌─ Cache Storage ({self.cache_dir}) {'─' * 36}{RESET}",
                f"    {DIM}Total  :{RESET} {WHITE}{stats['total_files']} files{RESET}  {DIM}•{RESET}  {BRIGHT_CYAN}{format_bytes(stats['total_bytes'])}{RESET}",
                f"    {DIM}{market.capitalize():<7}:{RESET} {WHITE}{stats['market_files']} files{RESET}  {DIM}•{RESET}  {BRIGHT_CYAN}{format_bytes(stats['market_bytes'])}{RESET}",
                f"    {DIM}Orphans:{RESET} {YELLOW if orphans else DIM}{len(orphans)} symbol(s) ({format_bytes(stats['orphaned_bytes'])}){RESET}",
                f"  {DIM}└{'─' * 68}{RESET}",
            ]
            choice = self._select_menu(
                "Home  ›  Settings  ›  Cache Storage",
                [
                    ("clean_orphans", f"Clean Orphaned Cache ({len(orphans)})", orphan_hint),
                    ("repair_gaps", "Check & Repair Cache Gaps", "Scan cached candles for missing intervals and backfill via REST"),
                    ("back", "Back", ""),
                ],
                allow_back=True,
                info_builder=lambda: info_lines,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            if choice == "clean_orphans":
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Clean Orphaned Cache")
                if not orphans:
                    print(f"\n  {GREEN}No orphaned cache directories found for {market}.{RESET}")
                    _pause()
                    continue
                print(f"\n  {YELLOW}Orphaned symbols in {market}:{RESET} {', '.join(orphans)}")
                print(f"  {DIM}Files: {stats['orphaned_files']}  •  Size: {format_bytes(stats['orphaned_bytes'])}{RESET}")
                try:
                    confirm = input(f"\n  {BRIGHT_CYAN}Delete these cached files? (y/N):{RESET} ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    confirm = "n"
                if confirm in ("y", "yes"):
                    res = cleanup_orphaned_cache(self.cache_dir, market=market, keep_symbols=symbols)
                    print(
                        f"\n  {GREEN}Cleaned {res['removed_symbols']} symbol(s), "
                        f"{res['removed_files']} file(s), freed {format_bytes(res['freed_bytes'])}.{RESET}"
                    )
                    _pause()
            elif choice == "repair_gaps":
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Check & Repair Gaps")
                if not symbols:
                    print(f"\n  {YELLOW}Watchlist is empty.{RESET}")
                    _pause()
                    continue
                print(f"\n  {DIM}Scanning {len(symbols)} symbol(s) across {len(intervals)} timeframe(s)...{RESET}")
                res = repair_watchlist_gaps(
                    symbols=symbols,
                    intervals=intervals,
                    market=market,
                    cache_dir=self.cache_dir,
                    cache_limit=params["cache_limit"],
                    timeout=self.timeout,
                    proxy=self.proxy,
                )
                print(f"  {DIM}Scanned files :{RESET} {res['scanned_files']}")
                print(f"  {DIM}Gaps detected :{RESET} {res['gaps_found']}")
                print(f"  {DIM}Files repaired:{RESET} {res['repaired_files']}")
                print(f"  {DIM}Candles healed:{RESET} {BRIGHT_GREEN}{res['healed_candles']}{RESET}")
                _pause()

    def _ensure_daemon_running(self) -> bool:
        """Start the single background daemon if it is not already running."""
        d_status = get_daemon_status(self.cache_dir)
        if d_status["running"]:
            return True
        params = self._sync_params()
        ns = argparse.Namespace(
            market=params["market"],
            intervals=",".join(params["intervals"]),
            cache_dir=self.cache_dir,
            cache_limit=params["cache_limit"],
            proxy=self.proxy,
            timeout=self.timeout,
        )
        return start_daemon_background(ns, market_explicit=True) == 0

    def _submenu_settings_connection(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_connection_settings_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  Connection",
                self._build_connection_settings_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "bg_toggle":
                d_status = get_daemon_status(self.cache_dir)
                d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
                cur_ws = bool((d_live or {}).get("ws", {}).get("running", False)) if d_status["running"] else False
                with self._state_lock:
                    self.state["ws_enabled"] = not cur_ws
                    self._save()
                if not cur_ws and not d_status["running"]:
                    self._ensure_daemon_running()
            elif choice == "auto_start":
                with self._state_lock:
                    self.state["auto_start_bg"] = not bool(self.state.get("auto_start_bg", False))
                    self._save()
            elif choice == "market":
                m_choice = self._select_menu(
                    "Home  ›  Settings  ›  Connection  ›  Select Market",
                    [
                        ("futures", "futures", "Binance USDT-M Perpetual Futures"),
                        ("spot", "spot", "Binance Spot Market"),
                        ("back", "Back", ""),
                    ],
                    allow_back=True,
                )
                if m_choice == "__EXIT__":
                    return "__EXIT__"
                if m_choice in ("spot", "futures"):
                    with self._state_lock:
                        self.state["market"] = m_choice
                        self._save()
            elif choice == "intervals":
                params = self._sync_params()
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Connection  ›  Timeframes")
                print(f"\n  {DIM}Current: {','.join(params['intervals'])}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}New timeframes (comma-separated, e.g. 4h,1h,15m,5m,1m):{RESET} ").strip()
                    if raw:
                        ivs = list(parse_intervals_arg(raw))
                        with self._state_lock:
                            self.state["intervals"] = ivs
                            self._save()
                        print(f"  {GREEN}Updated timeframes:{RESET} {','.join(ivs)}")
                        _pause()
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()
            elif choice == "proxy":
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Connection  ›  HTTP Proxy")
                print(f"\n  {DIM}Current: {self.proxy or '(none)'}{RESET}")
                print(f"  {DIM}Enter URL (e.g. http://127.0.0.1:7890) or 'off' to clear.{RESET}\n")
                try:
                    raw = input(f"  {BRIGHT_CYAN}Proxy:{RESET} ").strip()
                    if raw.lower() in ("off", "none", "clear"):
                        self.proxy = None
                        print(f"  {GREEN}Proxy cleared.{RESET}")
                        _pause()
                    elif raw:
                        self.proxy = raw
                        print(f"  {GREEN}Proxy set to:{RESET} {self.proxy}")
                        _pause()
                except (KeyboardInterrupt, EOFError):
                    pass

    def _submenu_settings_local_api(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_local_api_settings_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  Local API",
                self._build_local_api_settings_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "api_toggle":
                d_status = get_daemon_status(self.cache_dir)
                d_live = read_daemon_live_status(self.cache_dir) if d_status["running"] else None
                cur_api = bool((d_live or {}).get("api_running", False)) if d_status["running"] else bool(self.state.get("api_enabled", False))
                with self._state_lock:
                    new_en = not cur_api
                    self.state["api_enabled"] = new_en
                    if not d_status["running"] and new_en:
                        self.state["ws_enabled"] = bool(self.state.get("auto_start_bg", False))
                    self._save()
                if new_en and not d_status["running"]:
                    self._ensure_daemon_running()
            elif choice == "api_port":
                with self._state_lock:
                    cur_port = int(self.state.get("api_port", 8080))
                _clear_screen()
                self._render_status_header("Home  ›  Settings  ›  Local API  ›  Port")
                print(f"\n  {DIM}Current port: {cur_port}{RESET}")
                try:
                    raw = input(f"  {BRIGHT_CYAN}New port (1-65535):{RESET} ").strip()
                    if raw:
                        new_port = int(raw)
                        if not (1 <= new_port <= 65535):
                            raise ValueError("Port must be between 1 and 65535.")
                        with self._state_lock:
                            self.state["api_port"] = new_port
                            self._save()
                        d_status = get_daemon_status(self.cache_dir)
                        if d_status["running"]:
                            print(f"  {GREEN}REST API port saved ({new_port}); background service will apply it.{RESET}")
                        elif self.api_server.running:
                            ok = self.api_server.restart(new_port)
                            if not ok:
                                print(f"  {RED}[WARN] Saved port {new_port}, but restart failed: {self.api_server.last_error}{RESET}")
                            else:
                                print(f"  {GREEN}REST API restarted on 127.0.0.1:{new_port}{RESET}")
                        else:
                            print(f"  {GREEN}REST API port set to {new_port}.{RESET}")
                        _pause()
                except Exception as exc:
                    print(f"  {RED}[ERROR] {exc}{RESET}")
                    _pause()

    def _submenu_settings_general(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_general_settings_items()
            choice = self._select_menu(
                "Home  ›  Settings  ›  General",
                self._build_general_settings_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "ui_refresh":
                res = self._submenu_ui_refresh()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "cache_limit":
                res = self._submenu_cache_limit()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "cache_storage":
                res = self._submenu_cache_storage()
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "ratio":
                params = self._sync_params()
                if "BTCUSDT" not in params["symbols"]:
                    _clear_screen()
                    self._render_status_header("Home  ›  Settings  ›  General  ›  Cache BTC Pair")
                    print(f"\n  {YELLOW}BTCUSDT is not in your watchlist.{RESET}")
                    print(f"  {DIM}Cache BTC Pair stays OFF until BTCUSDT is added to the watchlist.{RESET}")
                    _pause()
                else:
                    with self._state_lock:
                        self.state["cache_ratio"] = not self.state.get("cache_ratio", True)
                        self._save()
            elif choice == "show_status":
                with self._state_lock:
                    self.state["show_home_status"] = not bool(self.state.get("show_home_status", True))
                    self._save()

    def _submenu_settings(self) -> Optional[str]:
        last = 0
        while True:
            items = self._build_settings_root_items()
            choice = self._select_menu(
                "Home  ›  Settings",
                self._build_settings_root_items,
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            res: Optional[str] = None
            if choice == "connection":
                res = self._submenu_settings_connection()
            elif choice == "local_api":
                res = self._submenu_settings_local_api()
            elif choice == "mcp_server":
                res = self._submenu_settings_mcp()
            elif choice == "general":
                res = self._submenu_settings_general()
            if res == "__EXIT__":
                return "__EXIT__"

    def run(self) -> int:
        _set_terminal_title(APP_TITLE)
        signal.signal(signal.SIGINT, signal.default_int_handler)
        write_tui_pid(self.cache_dir)

        # Attach to existing background service if running; otherwise start it if auto-start or API is enabled.
        d_status = get_daemon_status(self.cache_dir)
        if not d_status["running"]:
            want_ws = bool(self.state.get("auto_start_bg", False)) and bool(self.state.get("symbols"))
            want_api = bool(self.state.get("api_enabled", False))
            want_mcp = bool(self.state.get("mcp_enabled", False))
            if want_ws or want_api or want_mcp:
                with self._state_lock:
                    self.state["ws_enabled"] = want_ws
                    self._save()
                self._ensure_daemon_running()

        def _build_main_items() -> List[Tuple[str, str, str]]:
            ds = get_daemon_status(self.cache_dir)
            d_live = read_daemon_live_status(self.cache_dir) if ds["running"] else None
            ws_on = bool((d_live or {}).get("ws", {}).get("running", False)) if ds["running"] else False
            bg_hint = "WS Running" if ws_on else "Stopped"

            daemon_on = bool(self.state.get("daemon_mode", False))
            daemon_val = _C.wrap("ON", BRIGHT_GREEN, BOLD) if daemon_on else _C.wrap("OFF", RED)
            daemon_hint = (
                "Keep running in background after Exit (Enter to turn OFF)"
                if daemon_on
                else "Stop connections on Exit (Enter to turn ON)"
            )
            exit_hint = "Close window (keep Daemon running)" if daemon_on else "Stop connections and quit"

            return [
                ("watchlist", "Watchlist", "View coins, prices, cached TFs & BTC pair status"),
                ("settings", "Settings", f"Connection ({bg_hint}), REST API, timeframes, cache"),
                ("daemon_toggle", f"Daemon: {daemon_val}", daemon_hint),
                ("exit", "Exit", exit_hint),
            ]

        last = 0
        while True:
            items = _build_main_items()
            choice = self._select_menu(
                APP_HEADER_TITLE,
                _build_main_items,
                allow_back=False,
                initial_index=last,
                use_ui_refresh=True,
            )
            if choice in (None, "__EXIT__", "exit"):
                break
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            res: Optional[str] = None
            if choice == "watchlist":
                self._view_watchlist()
            elif choice == "settings":
                res = self._submenu_settings()
            elif choice == "daemon_toggle":
                with self._state_lock:
                    new_mode = not bool(self.state.get("daemon_mode", False))
                    self.state["daemon_mode"] = new_mode
                    self._save()
                if new_mode and not get_daemon_status(self.cache_dir)["running"]:
                    params = self._sync_params()
                    if params["symbols"] or self.state.get("api_enabled", False) or self.state.get("mcp_enabled", False):
                        with self._state_lock:
                            self.state["ws_enabled"] = bool(params["symbols"])
                            self._save()
                        self._ensure_daemon_running()
            if res == "__EXIT__":
                break

        keep_daemon = bool(self.state.get("daemon_mode", False))
        clear_tui_pid(self.cache_dir)
        if not keep_daemon and get_daemon_status(self.cache_dir)["running"]:
            stop_daemon(self.cache_dir)
        self.mcp_server.stop()
        self.api_server.stop()
        self.bg.stop()
        self._close_wake_pipe()
        _clear_screen()
        if keep_daemon and get_daemon_status(self.cache_dir)["running"]:
            print(f"{BRIGHT_GREEN}Daemon is running in background. Bye!{RESET}")
        else:
            print(f"{BRIGHT_CYAN}Bye!{RESET}")
        return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
