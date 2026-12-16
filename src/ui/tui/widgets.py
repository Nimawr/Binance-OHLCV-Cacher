"""Reusable TUI widgets: header box, live-frame wrappers, arrow-key menu, and pickers."""

from __future__ import annotations

import contextlib
import io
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

    def _render_monitor_header(self, title: str, monitor_lines: Optional[List[str]] = None) -> None:
        eol = "\x1b[K" if _C.ENABLED else ""
        inner_w = self._box_inner_width()
        local_time = ms_to_local(int(time.time() * 1000))[11:]
        app_parts = APP_HEADER_TITLE.rsplit(" v", 1)
        if len(app_parts) == 2:
            app_styled = f"{BRIGHT_CYAN}{BOLD}{app_parts[0]}{RESET} {CYAN}v{app_parts[1]}{RESET}"
        else:
            app_styled = f"{BRIGHT_CYAN}{BOLD}{APP_HEADER_TITLE}{RESET}"
        pad = " " * max(1, inner_w - len(APP_HEADER_TITLE) - len(local_time))
        print(f"\n  {app_styled}{pad}{DIM}{local_time}{RESET}{eol}")
        print(f"  {DIM}{'─' * inner_w}{RESET}{eol}")

        bc_source = "Home" if title == APP_HEADER_TITLE else title
        if "›" in bc_source:
            crumbs = [c.strip() for c in bc_source.split("›")]
            crumb_styled = f" {DIM}›{RESET} ".join(
                f"{BRIGHT_CYAN}{BOLD}{c}{RESET}" if idx == len(crumbs) - 1 else f"{DIM}{c}{RESET}"
                for idx, c in enumerate(crumbs)
            )
        else:
            crumb_styled = f"{BRIGHT_CYAN}{BOLD}{bc_source}{RESET}"
        print(f"  {crumb_styled}{eol}")
        with self._state_lock:
            show_status = bool(self.state.get("show_home_status", True))
        if show_status:
            print(eol)
            for line in self._monitor_lines() if monitor_lines is None else monitor_lines:
                print(f"{line}{eol}")
            print(eol)
            print(f"  {DIM}{'─' * inner_w}{RESET}{eol}")

    @staticmethod
    def _term_size() -> Tuple[int, int]:
        try:
            cur_size = shutil.get_terminal_size((104, 29))
            return (cur_size.columns, cur_size.lines)
        except Exception:
            return (104, 29)

    @staticmethod
    def _viewport_window(total: int, selected: int, max_rows: int) -> Tuple[int, int]:
        if max_rows <= 0 or total <= max_rows:
            return (0, total)
        start = max(0, min(selected - max_rows // 2, total - max_rows))
        return (start, start + max_rows)

    def _begin_live_frame(self, last_size: Optional[Tuple[int, int]]) -> Tuple[int, int]:
        cur_wh = self._term_size()
        if last_size is not None and cur_wh != last_size:
            _clear_screen()
        sys.stdout.write("\x1b[?7l\x1b[H")
        sys.stdout.flush()
        return cur_wh

    @staticmethod
    def _apply_scroll_key(key: str, scroll_y: int, term_rows: int) -> Optional[int]:
        if key == "WHEEL_UP":
            return max(0, scroll_y - 3)
        if key == "WHEEL_DOWN":
            return scroll_y + 3
        if key == "PGUP":
            return max(0, scroll_y - max(1, term_rows // 2))
        if key == "PGDN":
            return scroll_y + max(1, term_rows // 2)
        if key == "NOOP":
            return scroll_y
        return None

    @staticmethod
    def _ensure_line_visible(scroll_y: int, line_idx: int, term_rows: int) -> int:
        if term_rows <= 0:
            return 0
        if line_idx < scroll_y:
            return max(0, line_idx)
        if line_idx >= scroll_y + term_rows:
            return max(0, line_idx - term_rows + 1)
        return scroll_y

    def _write_live_frame(
        self,
        lines: Sequence[str],
        last_size: Optional[Tuple[int, int]],
        scroll_y: int = 0,
    ) -> Tuple[Tuple[int, int], int]:
        cur_wh = self._term_size()
        if last_size is not None and cur_wh != last_size:
            _clear_screen()
        term_rows = max(1, cur_wh[1])
        max_scroll = max(0, len(lines) - term_rows)
        clamped_scroll = max(0, min(scroll_y, max_scroll))
        eol = "\x1b[K" if _C.ENABLED else ""
        visible = [
            line if (not eol or line.endswith(eol)) else f"{line}{eol}"
            for line in lines[clamped_scroll : clamped_scroll + term_rows]
        ]
        body = "\n".join(visible)
        sys.stdout.write(f"\x1b[?2026h\x1b[?7l\x1b[H{body}\x1b[J\x1b[?7h\x1b[?2026l")
        sys.stdout.flush()
        return cur_wh, clamped_scroll

    @staticmethod
    def _format_key_hints(*pairs: Tuple[str, str]) -> str:
        return f"  {DIM}•  {RESET}".join(
            f"{DIM}{CYAN}{key}{RESET} {DIM}{desc}{RESET}" for key, desc in pairs
        )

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
        separator_after_keys: Optional[Sequence[str]] = None,
        boxed_sections: bool = True,
        highlight_bg: bool = False,
        subtitle: Optional[str] = None,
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
        scroll_y = 0
        follow_focus = False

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

                hdr_buf = io.StringIO()
                with contextlib.redirect_stdout(hdr_buf):
                    self._render_monitor_header(title)
                    if subtitle:
                        page_title = "Home" if title == APP_HEADER_TITLE else title.rsplit("›", 1)[-1].strip()
                        print(eol)
                        print(f"  {WHITE}{BOLD}{page_title}{RESET}{eol}")
                        print(f"  {DIM}{subtitle}{RESET}{eol}")
                    if info_builder is not None:
                        print(eol)
                        for line in info_builder():
                            print(f"{line}{eol}")
                    print(eol)
                header_lines = hdr_buf.getvalue().splitlines()

                end_keys = set(section_end_keys or ())
                sep_keys = set(separator_after_keys or ())
                active_sec_key: Optional[str] = None
                if section_headers:
                    cur_sec: Optional[str] = None
                    for j, (k_id, _, _) in enumerate(items):
                        if k_id in section_headers:
                            cur_sec = k_id
                        if j == idx:
                            active_sec_key = cur_sec
                            break
                        if k_id in end_keys or k_id in sep_keys:
                            cur_sec = None

                menu_lines: List[str] = []
                sel_line_idx = 0
                for i, (key_id, label, hint) in enumerate(items):
                    if section_headers and key_id in section_headers:
                        sec_title = section_headers[key_id]
                        if boxed_sections:
                            bar = "─" * max(2, 65 - len(sec_title))
                            menu_lines.append(f"  {BRIGHT_CYAN}{BOLD}┌─ {sec_title} {bar}{RESET}{eol}")
                        elif key_id == active_sec_key:
                            menu_lines.append(f"  {WHITE}{BOLD}{sec_title}{RESET}{eol}")
                        else:
                            menu_lines.append(f"  {DIM}{sec_title}{RESET}{eol}")
                    num = f"{i + 1}."
                    if i == idx:
                        sel_line_idx = len(menu_lines)
                        pointer = _C.wrap("❯", BRIGHT_CYAN, BOLD)
                        if highlight_bg:
                            sel_label = _pad_ansi(label, 35)
                            if RESET:
                                sel_label = sel_label.replace(RESET, RESET + BG_SELECT + WHITE + BOLD)
                            lbl = _C.wrap(f" {num:<3} {sel_label}", BG_SELECT, WHITE, BOLD)
                        else:
                            sel_label = _pad_ansi(label, 35)
                            if RESET:
                                sel_label = sel_label.replace(RESET, RESET + BRIGHT_CYAN + BOLD)
                            lbl = f" {BRIGHT_CYAN}{BOLD}{num:<3}{RESET} {BRIGHT_CYAN}{BOLD}{sel_label}{RESET}"
                        h_txt = f"  {CYAN}{hint}{RESET}" if hint else ""
                        menu_lines.append(f"  {pointer} {lbl}{h_txt}{eol}")
                    else:
                        lbl = f" {DIM}{num:<3}{RESET} {_pad_ansi(label, 35)}"
                        h_txt = f"  {DIM}{hint}{RESET}" if hint else ""
                        menu_lines.append(f"    {lbl}{h_txt}{eol}")
                    if key_id in end_keys:
                        menu_lines.append(f"  {DIM}└{'─' * 68}{RESET}{eol}")
                        menu_lines.append(eol)
                    elif key_id in sep_keys:
                        menu_lines.append(eol)

                nav_hint = self._format_key_hints(
                    ("↑/↓", "Move"),
                    ("Enter", "Select"),
                    ("1-9", "Quick Pick"),
                    ("Esc/←", "Back") if allow_back else ("q", "Quit"),
                )
                footer_lines = [eol, f"  {nav_hint}{eol}"]

                _, term_rows = self._term_size()
                all_lines = header_lines + menu_lines + footer_lines
                focus_line = len(header_lines) + sel_line_idx
                if follow_focus:
                    scroll_y = self._ensure_line_visible(scroll_y, focus_line, term_rows)
                    follow_focus = False

                last_term_size, scroll_y = self._write_live_frame(
                    all_lines,
                    last_term_size,
                    scroll_y=scroll_y,
                )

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
                new_scroll = self._apply_scroll_key(key, scroll_y, term_rows)
                if new_scroll is not None:
                    scroll_y = new_scroll
                    continue
                if key in ("UP", "k", "K"):
                    idx = (idx - 1) % len(items)
                    follow_focus = True
                elif key in ("DOWN", "j", "J"):
                    idx = (idx + 1) % len(items)
                    follow_focus = True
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
