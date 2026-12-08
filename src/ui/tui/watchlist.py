"""Watchlist table, coin detail overview, candle inspector, and add/remove flows."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.cache import (
    _get_ohlcv_smart,
    fetch_ratio_ohlcv,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
    sync_watchlist,
)
from core.config import ms_to_local, normalize_symbol
from core.formatters import _format_watch_line
from services.daemon import read_daemon_live_status
from services.indicators import compute_indicators
from .terminal import (
    BG_SELECT,
    BOLD,
    BRIGHT_CYAN,
    BRIGHT_GREEN,
    BRIGHT_RED,
    CYAN,
    DIM,
    GREEN,
    RED,
    RESET,
    WHITE,
    YELLOW,
    _C,
    _TtyNoEcho,
    _clear_screen,
    _pause,
)


class _WatchlistMixin:
    """Watchlist views and coin inspection actions for _InteractiveShell."""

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

            is_sel = i == selected_idx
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

        add_is_sel = selected_idx == len(symbols)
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
            open_px = float(show_candle["open"])
            high_px = float(show_candle["high"])
            low_px = float(show_candle["low"])
            close_px = float(show_candle["close"])
            chg = ((close_px - open_px) / open_px * 100.0) if open_px else 0.0
            c_col = BRIGHT_GREEN if close_px >= open_px else BRIGHT_RED
            candle_str = (
                f"{DIM}({show_iv}){RESET} "
                f"O:{WHITE}{open_px:g}{RESET} H:{WHITE}{high_px:g}{RESET} L:{WHITE}{low_px:g}{RESET} "
                f"C:{c_col}{close_px:g} ({chg:+.2f}%){RESET}"
            )

        tf_str = _C.wrap(
            f"{len(cached_tfs)}/{len(intervals)}",
            BRIGHT_GREEN if len(cached_tfs) == len(intervals) and cached_tfs else YELLOW,
        )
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
        pair_hint = f"{sym} or {sym.replace('USDT', '')}/BTC" if sym != "BTCUSDT" else sym
        return [
            ("inspect", "Inspect Candles", f"View colored {pair_hint} candles"),
            ("remove_one", f"Remove {sym}", f"Remove {sym} from watchlist"),
            ("back", "Back", "Return to Watchlist"),
        ]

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
            open_px = float(c["open"])
            high_px = float(c["high"])
            low_px = float(c["low"])
            close_px = float(c["close"])
            vol = float(c["volume"])
            chg = ((close_px - open_px) / open_px * 100.0) if open_px else 0.0
            row_col = BRIGHT_GREEN if close_px >= open_px else BRIGHT_RED
            dt_str = ms_to_local(int(c["timestamp"])) if c.get("timestamp") else str(c.get("datetime_utc", ""))
            cls_str = "Y" if c.get("is_closed") else "N"
            print(
                f"  {row_col}{dt_str:<21} "
                f"{open_px:>11.6g} {high_px:>11.6g} {low_px:>11.6g} {close_px:>11.6g} "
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
                total_rows = len(symbols) + 1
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
