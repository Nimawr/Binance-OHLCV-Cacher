"""Reusable TUI widgets: header box, live-frame wrappers, arrow-key menu, and pickers."""

from __future__ import annotations

import shutil
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.config import ms_to_local, normalize_interval
from .terminal import (
    APP_DESCRIPTION_LINES,
    APP_GITHUB_URL,
    APP_HEADER_TITLE,
    BG_SELECT,
    BOLD,
    BRIGHT_CYAN,
    CYAN,
    DIM,
    RESET,
    WHITE,
    _C,
    _TtyNoEcho,
    _clear_screen,
    _pad_ansi,
    _read_key,
)


class _WidgetsMixin:
    """Shared layout, header, menu, and picker helpers for _InteractiveShell."""

    def _box_inner_width(self) -> int:
        try:
            cols = shutil.get_terminal_size((104, 29)).columns
        except Exception:
            cols = 104
        return min(96, max(72, cols - 8))

    def _render_status_header(self, title: str, status_lines: Optional[List[str]] = None) -> None:
        eol = "\x1b[K" if sys.stdout.isatty() else ""
        inner_w = self._box_inner_width()
        border_w = inner_w + 4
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
            for line in self._bg_status_lines() if status_lines is None else status_lines:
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
        """Render an arrow-key navigable menu with optional live refresh."""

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
                    return None if allow_back else "__EXIT__"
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

    def _pick_interval(self, title: str) -> Optional[str]:
        with self._state_lock:
            intervals = list(self.state["intervals"])
        items: List[Tuple[str, str, str]] = [(iv, iv, "tracked timeframe") for iv in intervals]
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
