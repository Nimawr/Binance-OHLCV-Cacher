"""Watchlist table, coin detail overview, candle inspector, and add/remove flows."""

from __future__ import annotations

import contextlib
import io
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.cache import (
    _get_ohlcv_smart,
    backfill_symbol_history,
    fetch_ratio_ohlcv,
    format_bytes,
    get_series_history_info,
    prune_history_before,
    read_cached_meta,
    read_cached_ohlcv,
    read_cached_ratio_meta,
    read_cached_ratio_ohlcv,
    repair_watchlist_gaps,
    resolve_history_target_ms,
    sync_watchlist,
)
from core.config import _interval_to_ms, ms_to_local, normalize_symbol
from core.formatters import _format_watch_line
from services.daemon import read_daemon_live_status
from services.daemon.live import read_watchlist_ticks, watchlist_listener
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
    ORANGE,
    RED,
    RESET,
    WHITE,
    YELLOW,
    _C,
    _TtyNoEcho,
    _clear_screen,
    _pause,
    _wait_key_timeout,
)


class _WatchlistMixin:
    """Watchlist views and coin inspection actions for _InteractiveShell."""

    @staticmethod
    def _pending_intervals_for_symbol(
        market: str,
        sym: str,
        intervals: Sequence[str],
        repair_keys: set[str],
        cache_ratio: bool,
    ) -> Tuple[set[str], set[str]]:
        pending = {iv for iv in intervals if f"{market}:{sym}:{iv}" in repair_keys}
        if sym == "BTCUSDT":
            return pending, set()
        ratio_pending = {
            iv
            for iv in intervals
            if f"{market}:{sym}/BTCUSDT:{iv}" in repair_keys
            or (cache_ratio and (iv in pending or f"{market}:BTCUSDT:{iv}" in repair_keys))
        }
        return pending, ratio_pending

    def _watchlist_cache_rows(self, params: Dict[str, Any]) -> Dict[str, Any]:
        market = params["market"]
        rows = {}
        for sym in params["symbols"]:
            candles = {}
            cached_ratios: set[str] = set()
            for iv in params["intervals"]:
                meta = read_cached_meta(sym, iv, market=market, cache_dir=self.cache_dir)
                if meta and int(meta.get("count") or 0) > 0:
                    candles[iv] = meta
                if sym != "BTCUSDT":
                    if self.bg.running and params.get("cache_ratio"):
                        if self.bg.get_live_candles(market, sym, iv, limit=1) and self.bg.get_live_candles(market, "BTCUSDT", iv, limit=1):
                            cached_ratios.add(iv)
                    else:
                        ratio_meta = read_cached_ratio_meta(sym, "BTCUSDT", iv, market=market, cache_dir=self.cache_dir)
                        if ratio_meta and int(ratio_meta.get("count") or 0) > 0:
                            cached_ratios.add(iv)
            rows[sym] = (candles, cached_ratios)
        return rows

    def _format_price_diff_parts(self, market: str, sym: str, latest_price: str) -> Tuple[str, str, str]:
        prev_prices: Dict[Tuple[str, str], Tuple[float, str, int, int]] = getattr(
            self, "_watchlist_prev_prices", {},
        )
        self._watchlist_prev_prices = prev_prices
        prc_dir = 0
        prc_diff_idx = len(latest_price)
        if latest_price != "-":
            try:
                curr_val = float(latest_price)
            except ValueError:
                curr_val = None
            if curr_val is not None:
                prev_entry = prev_prices.get((market, sym))
                if prev_entry is None:
                    prev_prices[(market, sym)] = (curr_val, latest_price, 0, len(latest_price))
                else:
                    prev_val, prev_str, prev_dir, prev_diff = prev_entry
                    if curr_val != prev_val:
                        prc_dir = 1 if curr_val > prev_val else -1
                        int_curr = latest_price.split(".", 1)[0]
                        int_prev = prev_str.split(".", 1)[0]
                        if len(int_curr) != len(int_prev):
                            prc_diff_idx = 0
                        else:
                            limit_idx = min(len(prev_str), len(latest_price))
                            prc_diff_idx = limit_idx
                            for k in range(limit_idx):
                                if prev_str[k] != latest_price[k]:
                                    prc_diff_idx = k
                                    break
                        prev_prices[(market, sym)] = (curr_val, latest_price, prc_dir, prc_diff_idx)
                    else:
                        prc_dir = prev_dir
                        prc_diff_idx = min(prev_diff, len(latest_price))
        tv_up = _C._code("\x1b[38;5;36m")
        tv_down = _C._code("\x1b[38;5;203m")
        chg_color = tv_up if prc_dir > 0 else (tv_down if prc_dir < 0 else WHITE)
        return latest_price[:prc_diff_idx], latest_price[prc_diff_idx:], chg_color

    def _render_watchlist_table(
        self, selected_idx: int = 0, *, params: Optional[Dict[str, Any]] = None,
        cache_rows: Optional[Dict[str, Any]] = None, live_ticks: Optional[Dict[str, Any]] = None,
        monitor_lines: Optional[List[str]] = None,
        cache_repairs: Optional[Sequence[str]] = None,
        cache_repair_errors: Optional[Dict[str, str]] = None,
        show_overview: bool = False,
        max_table_rows: Optional[int] = None,
    ) -> List[str]:
        self._render_monitor_header("Home  ›  Watchlist", monitor_lines=monitor_lines)
        if params is None:
            params = self._sync_params()
        symbols = params["symbols"]
        market = params["market"]
        intervals = params["intervals"]

        if not symbols:
            print(f"\n  {YELLOW}Watchlist is empty.{RESET} Press {BOLD}a{RESET} or {BOLD}Enter{RESET} to add coin(s).")
            return []

        now_ms = int(time.time() * 1000)
        eol = "\x1b[K" if _C.ENABLED else ""
        if cache_rows is None:
            cache_rows = self._watchlist_cache_rows(params)
        if live_ticks is None or cache_repairs is None or cache_repair_errors is None:
            daemon_status = None if self.bg.running else (read_daemon_live_status(self.cache_dir) or {})
            if live_ticks is None:
                live_ticks = (
                    self.bg.live_ticks_snapshot()
                    if self.bg.running
                    else (daemon_status or {}).get("live_ticks", {})
                )
            ws_status = self.bg.status_dict() if self.bg.running else (daemon_status or {}).get("ws", {})
            if cache_repairs is None:
                cache_repairs = ws_status.get("cache_repairs", [])
            if cache_repair_errors is None:
                cache_repair_errors = ws_status.get("cache_repair_errors", {})

        if show_overview:
            print(eol)
            sel_sym = symbols[max(0, min(selected_idx, len(symbols) - 1))]
            for line in self._coin_info_lines(sel_sym, params=params, live_ticks=live_ticks):
                print(f"{line}{eol}")

        repair_keys = set(cache_repairs)
        error_keys = set(cache_repair_errors)
        tf_width = max(5, 2 * len(str(len(intervals))) + 1)
        upd_width = 4
        show_chg = bool(params.get("watchlist_show_chg", True)) and bool(intervals)
        show_chg_pct = bool(params.get("watchlist_show_chg_pct", True)) and bool(intervals)
        chg_iv = str(params.get("watchlist_chg_interval", "1h"))
        if (show_chg or show_chg_pct) and chg_iv not in intervals:
            chg_iv = intervals[0]

        inner_w = self._box_inner_width()
        n_gaps = 3 + (1 if show_chg else 0) + (1 if show_chg_pct else 0)
        content_w = 32 + (10 if show_chg else 0) + (8 if show_chg_pct else 0) + tf_width + upd_width
        total_gap = max(n_gaps * 2, inner_w - content_w)
        base_g, rem_g = divmod(total_gap, n_gaps)
        gaps = [" " * (base_g + (1 if idx_g < rem_g else 0)) for idx_g in range(n_gaps)]

        g_idx = 0
        g_sym_prc = gaps[g_idx]; g_idx += 1
        g_after_prc = gaps[g_idx]; g_idx += 1
        g_after_chg = gaps[g_idx] if show_chg else ""
        if show_chg:
            g_idx += 1
        g_after_pct = gaps[g_idx] if show_chg_pct else ""
        if show_chg_pct:
            g_idx += 1
        g_tfs_tick = gaps[g_idx]

        hdr_parts = f"{BOLD}{'#':<3} {'SYMBOL':<12}{g_sym_prc}{'PRICE':>11}"
        if show_chg:
            hdr_parts += f"{g_after_prc}{'CHG':>10}"
            if show_chg_pct:
                hdr_parts += f"{g_after_chg}{'CHG%':>8}"
                hdr_parts += f"{g_after_pct}"
            else:
                hdr_parts += f"{g_after_chg}"
        elif show_chg_pct:
            hdr_parts += f"{g_after_prc}{'CHG%':>8}{g_after_pct}"
        else:
            hdr_parts += f"{g_after_prc}"
        hdr_parts += f"{'TFs':^{tf_width}}{g_tfs_tick}{'TICK':^{upd_width}}{RESET}"

        print(f"\n    {hdr_parts}")
        print(f"  {DIM}{'─' * max(inner_w, content_w + total_gap)}{RESET}")

        r_start, r_end = (
            self._viewport_window(len(symbols), selected_idx, max_table_rows)
            if max_table_rows is not None
            else (0, len(symbols))
        )
        for i in range(r_start, r_end):
            sym = symbols[i]
            idx = i + 1
            cache_ratio_on = bool(params.get("cache_ratio"))
            pending, ratio_pending = self._pending_intervals_for_symbol(
                market, sym, intervals, repair_keys, cache_ratio_on,
            )
            failed, ratio_failed = self._pending_intervals_for_symbol(
                market, sym, intervals, error_keys, cache_ratio_on,
            )
            row_entry = cache_rows[sym]
            cached_candles = row_entry[0]
            raw_ratios = row_entry[1]
            ratio_ready_ivs: set[str] = set()
            if isinstance(raw_ratios, int):
                ratio_count = max(0, raw_ratios - len(ratio_pending))
            else:
                btc_cached = cache_rows.get("BTCUSDT", ({}, set()))[0] if "BTCUSDT" in cache_rows else {}
                for iv in intervals:
                    if iv in ratio_pending:
                        continue
                    if iv in raw_ratios:
                        ratio_ready_ivs.add(iv)
                    elif cache_ratio_on and sym != "BTCUSDT":
                        if (
                            self.bg.running
                            and self.bg.get_live_candles(market, sym, iv, limit=1)
                            and self.bg.get_live_candles(market, "BTCUSDT", iv, limit=1)
                        ) or (iv in cached_candles and iv in btc_cached):
                            ratio_ready_ivs.add(iv)
                ratio_count = len(ratio_ready_ivs)

            usdt_ready_ivs: set[str] = set()
            latest_price = "-"
            latest_price_ms = -1
            latest_upd_ms = 0
            for iv in intervals:
                live = live_ticks.get(f"{market}:{sym}:{iv}")
                if iv in cached_candles or live:
                    if iv not in pending:
                        usdt_ready_ivs.add(iv)
                    meta = cached_candles.get(iv, {})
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

            if latest_upd_ms:
                age_s = max(0, (now_ms - latest_upd_ms) // 1000)
                age_color = BRIGHT_GREEN if age_s < 120 else (YELLOW if age_s < 3600 else RED)
                if age_s < 60:
                    age_lbl = f"{age_s}s"
                elif age_s < 3600:
                    age_lbl = f"{age_s // 60}m"
                elif age_s < 86400:
                    age_lbl = f"{age_s // 3600}h"
                else:
                    age_lbl = f"{age_s // 86400}d"
                upd_str = _C.wrap(f"{age_lbl:^{upd_width}}", age_color)
            else:
                upd_str = _C.wrap(f"{'none':^{upd_width}}", RED)

            if cache_ratio_on and sym != "BTCUSDT":
                effective_pending = pending | ratio_pending
                effective_failed = failed | ratio_failed
                if isinstance(raw_ratios, int):
                    effective_count = min(len(usdt_ready_ivs), ratio_count)
                else:
                    effective_count = len(usdt_ready_ivs & ratio_ready_ivs)
                has_partial_usdt = len(usdt_ready_ivs) > 0
            else:
                effective_pending = pending
                effective_failed = failed
                effective_count = len(usdt_ready_ivs)
                has_partial_usdt = False

            if effective_failed:
                tf_color = RED
            elif effective_pending:
                tf_color = ORANGE
            elif effective_count == len(intervals) and effective_count > 0:
                tf_color = BRIGHT_GREEN
            elif effective_count > 0 or has_partial_usdt:
                tf_color = YELLOW
            else:
                tf_color = DIM
            if effective_failed:
                tf_label = f"{effective_count}/{len(intervals)}!"
            elif effective_count or effective_pending or has_partial_usdt:
                tf_label = f"{effective_count}/{len(intervals)}"
            else:
                tf_label = "0"
            tf_pad_total = max(0, tf_width - len(tf_label))
            tf_pad_l = tf_pad_total // 2
            tf_pad_r = tf_pad_total - tf_pad_l
            tf_str = f"{' ' * tf_pad_l}{_C.wrap(tf_label, tf_color)}{' ' * tf_pad_r}"

            tv_up = _C._code("\x1b[38;5;36m")
            tv_down = _C._code("\x1b[38;5;203m")
            unchanged_part, changed_part, chg_color = self._format_price_diff_parts(market, sym, latest_price)
            prc_pad = " " * max(0, 11 - len(latest_price))
            prc_cell = (
                prc_pad
                + (f"{WHITE}{unchanged_part}{RESET}" if unchanged_part else "")
                + (f"{chg_color}{changed_part}{RESET}" if changed_part else "")
            )

            chg_cells = ""
            if show_chg or show_chg_pct:
                chg_str = "-"
                pct_str = "-"
                chg_col = DIM
                if latest_price != "-":
                    try:
                        curr_px = float(latest_price)
                    except ValueError:
                        curr_px = None
                    if curr_px is not None:
                        ref_candles = None
                        if self.bg.running:
                            ram_res = self.bg.get_live_candles(market, sym, chg_iv, limit=1)
                            if ram_res:
                                ref_candles = ram_res.get("candles")
                        elif chg_iv in cached_candles:
                            disk_res = read_cached_ohlcv(
                                sym, chg_iv, market=market, cache_dir=self.cache_dir, limit=1,
                            )
                            if disk_res:
                                ref_candles = disk_res.get("candles")
                        if ref_candles:
                            base_px = float(ref_candles[-1].get("open") or 0.0)
                            if base_px > 0:
                                diff_px = curr_px - base_px
                                pct_px = (diff_px / base_px) * 100.0
                                dec = len(latest_price.split(".", 1)[1]) if "." in latest_price else 2
                                chg_str = f"{abs(diff_px):.{dec}f}"
                                pct_str = f"{abs(pct_px):.2f}%"
                                chg_col = tv_up if diff_px > 0 else (tv_down if diff_px < 0 else DIM)
                if show_chg:
                    chg_pad = " " * max(0, 10 - len(chg_str))
                    chg_cells += f"{g_after_prc}{chg_pad}{_C.wrap(chg_str, chg_col)}"
                    if show_chg_pct:
                        pct_pad = " " * max(0, 8 - len(pct_str))
                        chg_cells += f"{g_after_chg}{pct_pad}{_C.wrap(pct_str, chg_col)}{g_after_pct}"
                    else:
                        chg_cells += g_after_chg
                elif show_chg_pct:
                    pct_pad = " " * max(0, 8 - len(pct_str))
                    chg_cells += f"{g_after_prc}{pct_pad}{_C.wrap(pct_str, chg_col)}{g_after_pct}"
            else:
                chg_cells = g_after_prc

            is_sel = i == selected_idx
            if is_sel and (sys.stdout.isatty() or _C.ENABLED):
                pointer = _C.wrap("❯", BRIGHT_CYAN, BOLD)
                sym_cell = f"{BRIGHT_CYAN}{BOLD}{sym:<12}{RESET}"
            else:
                pointer = " "
                sym_cell = f"{WHITE}{BOLD}{sym:<12}{RESET}"

            print(
                f"  {pointer} {DIM}{idx:<3}{RESET} {sym_cell}{g_sym_prc}"
                f"{prc_cell}{chg_cells}{tf_str}{g_tfs_tick}"
                f"{upd_str}{eol}"
            )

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

    def _coin_info_lines(
        self,
        sym: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        live_ticks: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        if params is None:
            params = self._sync_params()
        market = params["market"]
        intervals = params["intervals"]
        now_ms = int(time.time() * 1000)

        cached_tfs: List[str] = []
        ratio_tfs: List[str] = []
        latest_price = "-"
        latest_upd_ms = 0
        preferred_iv = str(params.get("watchlist_chg_interval", "1h"))
        if preferred_iv not in intervals:
            preferred_iv = intervals[0] if intervals else "1h"
        fixed_candle: Optional[Dict[str, Any]] = None
        fixed_iv = preferred_iv
        fallback_candle: Optional[Dict[str, Any]] = None
        fallback_iv = "-"
        d_live = None if (self.bg.running or live_ticks is not None) else read_daemon_live_status(self.cache_dir)
        d_ticks = live_ticks if live_ticks is not None else (d_live or {}).get("live_ticks", {})
        ws_status = self.bg.status_dict() if self.bg.running else (d_live or {}).get("ws", {})
        repair_keys = set(ws_status.get("cache_repairs", []))
        error_keys = set((ws_status.get("cache_repair_errors") or {}).keys())
        pending, ratio_pending = self._pending_intervals_for_symbol(
            market, sym, intervals, repair_keys, bool(params.get("cache_ratio")),
        )
        failed, ratio_failed = self._pending_intervals_for_symbol(
            market, sym, intervals, error_keys, bool(params.get("cache_ratio")),
        )

        for iv in intervals:
            cached = (
                self.bg.get_live_candles(market, sym, iv, limit=1)
                if self.bg.running
                else None
            )
            if cached is None:
                cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=self.cache_dir, limit=1)
            live = (
                d_ticks.get(f"{market}:{sym}:{iv}")
                if live_ticks is not None
                else (
                    self.bg.get_live_tick(market, sym, iv)
                    if self.bg.running
                    else d_ticks.get(f"{market}:{sym}:{iv}")
                )
            )
            if cached and cached.get("candles"):
                if iv not in pending:
                    cached_tfs.append(iv)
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
                if iv not in pending:
                    cached_tfs.append(iv)
                upd_ms = int(live.get("updated_at_ms") or 0)
                if upd_ms >= latest_upd_ms:
                    latest_upd_ms = upd_ms
                    latest_price = str(live.get("close", "-"))

            if sym != "BTCUSDT":
                if self.bg.running and params.get("cache_ratio"):
                    rc = self.bg.get_live_ratio_candles(market, sym, "BTCUSDT", iv, limit=1)
                else:
                    rc = read_cached_ratio_ohlcv(sym, "BTCUSDT", iv, market=market, cache_dir=self.cache_dir)
                if rc and rc.get("candles") and iv not in ratio_pending:
                    ratio_tfs.append(iv)

        if latest_upd_ms:
            age_s = max(0, (now_ms - latest_upd_ms) // 1000)
            age_col = BRIGHT_GREEN if age_s < 120 else (YELLOW if age_s < 3600 else RED)
            if age_s < 60:
                age_lbl = f"{age_s}s"
            elif age_s < 3600:
                age_lbl = f"{age_s // 60}m"
            elif age_s < 86400:
                age_lbl = f"{age_s // 3600}h"
            else:
                age_lbl = f"{age_s // 86400}d"
            upd_str = _C.wrap(age_lbl, age_col)
        else:
            upd_str = f"{RED}none{RESET}"

        tv_up = _C._code("\x1b[38;5;36m")
        tv_down = _C._code("\x1b[38;5;203m")
        show_candle = fixed_candle if fixed_candle is not None else fallback_candle
        show_iv = fixed_iv if fixed_candle is not None else fallback_iv
        candle_str = f"{DIM}-{RESET}"
        chg_part = ""
        if show_candle is not None:
            open_px = float(show_candle["open"])
            high_px = float(show_candle["high"])
            low_px = float(show_candle["low"])
            close_px = float(show_candle["close"])
            vol = float(show_candle.get("volume") or 0.0)
            diff_px = close_px - open_px
            chg = (diff_px / open_px * 100.0) if open_px else 0.0
            c_col = tv_up if close_px >= open_px else tv_down
            o_str, c_str = f"{open_px:g}", f"{close_px:g}"
            dec = max(
                len(o_str.split(".", 1)[1]) if "." in o_str else 0,
                len(c_str.split(".", 1)[1]) if "." in c_str else 0,
            )
            if vol >= 1_000_000_000:
                vol_str = f"{vol / 1_000_000_000:.2f}B"
            elif vol >= 1_000_000:
                vol_str = f"{vol / 1_000_000:.2f}M"
            elif vol >= 1_000:
                vol_str = f"{vol / 1_000:.2f}K"
            else:
                vol_str = f"{vol:.2f}" if vol > 0 else "0"
            candle_str = (
                f"{DIM}({show_iv}){RESET} "
                f"{DIM}O:{RESET}{c_col}{open_px:g}{RESET}  "
                f"{DIM}H:{RESET}{c_col}{high_px:g}{RESET}  "
                f"{DIM}L:{RESET}{c_col}{low_px:g}{RESET}  "
                f"{DIM}C:{RESET}{c_col}{close_px:g} {diff_px:+.{dec}f} ({chg:+.2f}%){RESET}  "
                f"{DIM}Vol:{RESET}{c_col}{vol_str}{RESET}"
            )

        if failed:
            tf_col = RED
        elif pending:
            tf_col = ORANGE
        elif len(cached_tfs) == len(intervals) and cached_tfs:
            tf_col = BRIGHT_GREEN
        elif cached_tfs:
            tf_col = YELLOW
        else:
            tf_col = DIM
        tf_lbl = f"{len(cached_tfs)}/{len(intervals)}!" if failed else f"{len(cached_tfs)}/{len(intervals)}"
        tf_str = _C.wrap(tf_lbl, tf_col)
        ratio_part = ""
        if sym != "BTCUSDT" and params.get("cache_ratio"):
            if ratio_failed:
                r_col = RED
            elif ratio_pending:
                r_col = ORANGE
            elif len(ratio_tfs) == len(intervals) and ratio_tfs:
                r_col = BRIGHT_GREEN
            elif ratio_tfs:
                r_col = YELLOW
            else:
                r_col = DIM
            r_lbl = f"{len(ratio_tfs)}/{len(intervals)}!" if ratio_failed else f"{len(ratio_tfs)}/{len(intervals)}"
            ratio_part = f"  {DIM}•{RESET}  {DIM}BTC Pair:{RESET} {_C.wrap(r_lbl, r_col)}"

        unchanged_px, changed_px, px_col = self._format_price_diff_parts(market, sym, latest_price)
        price_str = (
            (f"{WHITE}{BOLD}{unchanged_px}{RESET}" if unchanged_px else "")
            + (f"{px_col}{BOLD}{changed_px}{RESET}" if changed_px else "")
        )
        return [
            f"  {BRIGHT_CYAN}{BOLD}{sym} Overview{RESET}",
            f"  {DIM}│{RESET} {DIM}Price  :{RESET} {price_str}  {DIM}•{RESET}  {DIM}Tick:{RESET} {upd_str}",
            f"  {DIM}│{RESET} {DIM}Candle :{RESET} {candle_str}",
        ]

    def _build_coin_detail_items(self, sym: str) -> List[Tuple[str, str, str]]:
        params = self._sync_params()
        market = params["market"]
        sym_dir = Path(self.cache_dir) / market / sym
        disk_bytes = 0
        if sym_dir.is_dir():
            for p in sym_dir.rglob("*"):
                if p.is_file() and p.name != "manifest.json":
                    try:
                        disk_bytes += p.stat().st_size
                    except OSError:
                        pass
        hist_label = f"History ({format_bytes(disk_bytes)})" if disk_bytes > 0 else "History"
        return [
            ("history", f"{hist_label} {DIM}›{RESET}", f"View cached history & backfill {sym}"),
            ("remove_one", f"Remove {sym} {DIM}›{RESET}", f"Remove {sym} from watchlist"),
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
                f"Home  ›  Watchlist  ›  {sym}  ›  Inspect Candles",
                [
                    ("usdt", sym, f"Inspect {sym} candles"),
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
        iv = self._pick_interval(f"Home  ›  Watchlist  ›  {label}  ›  Inspect")
        if not iv:
            return None

        _clear_screen()
        self._render_monitor_header(f"Home  ›  Watchlist  ›  {label}  ›  {iv}")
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
            full_cached = None
            if self.bg.running:
                full_cached = (
                    self.bg.get_live_ratio_candles(market, sym, "BTCUSDT", iv, limit=self.cache_limit)
                    if mode == "btc"
                    else self.bg.get_live_candles(market, sym, iv, limit=self.cache_limit)
                )
            if full_cached is None:
                full_cached = (
                    read_cached_ratio_ohlcv(sym, "BTCUSDT", iv, market=market, cache_dir=self.cache_dir)
                    if mode == "btc"
                    else read_cached_ohlcv(sym, iv, market=market, cache_dir=self.cache_dir, limit=self.cache_limit)
                )
            if mode == "btc" and res is not None:
                pass
            self._render_colored_candles(res, full_candles=(full_cached or {}).get("candles"))
        except Exception as exc:
            print(f"\n  {RED}[ERROR] {exc}{RESET}")
        _pause()
        return None

    def _action_coin_backfill(self, sym: str) -> Optional[str]:
        params = self._sync_params()
        market = params["market"]
        intervals = params["intervals"]

        tf_items = [("__ALL__", "All Configured Timeframes", f"Backfill {', '.join(intervals)}")]
        for iv in intervals:
            info = get_series_history_info(sym, iv, market=market, cache_dir=self.cache_dir)
            if info and info.get("start_utc"):
                hint = f"Cached from {str(info['start_utc'])[:10]} ({info['count']:,} candles)"
            else:
                hint = "Not cached yet"
            tf_items.append((iv, iv, hint))
        tf_items.append(("back", "Back", ""))

        tf_choice = self._select_menu(
            f"Home  ›  Watchlist  ›  {sym}  ›  Backfill  ›  Timeframe",
            tf_items,
            allow_back=True,
        )
        if tf_choice == "__EXIT__":
            return "__EXIT__"
        if tf_choice is None or tf_choice == "back":
            return None

        target_intervals = list(intervals) if tf_choice == "__ALL__" else [tf_choice]
        range_choice = self._select_menu(
            f"Home  ›  Watchlist  ›  {sym}  ›  Backfill  ›  Range",
            [
                ("30d", "Last 30 Days", "Fetch back to 30 days ago"),
                ("6m", "Last 6 Months", "Fetch back to 6 months ago"),
                ("1y", "Last 1 Year", "Fetch back to 1 year ago"),
                ("3y", "Last 3 Years", "Fetch back to 3 years ago"),
                ("max", "All Available (since 2017)", "Fetch full Binance history"),
                ("custom", "Custom Start Date (YYYY-MM-DD)", "Specify exact start date"),
                ("back", "Back", ""),
            ],
            allow_back=True,
        )
        if range_choice == "__EXIT__":
            return "__EXIT__"
        if range_choice is None or range_choice == "back":
            return None

        target_ms: Optional[int] = None
        if range_choice == "custom":
            _clear_screen()
            self._render_monitor_header(f"Home  ›  Watchlist  ›  {sym}  ›  Backfill  ›  Custom Date")
            try:
                raw = input(f"\n  {BRIGHT_CYAN}Start date (YYYY-MM-DD):{RESET} ").strip()
                if not raw:
                    return None
                target_ms = resolve_history_target_ms(raw)
                if target_ms is None:
                    raise ValueError("Invalid date format. Use YYYY-MM-DD.")
            except Exception as exc:
                print(f"  {RED}[ERROR] {exc}{RESET}")
                _pause()
                return None
        else:
            target_ms = resolve_history_target_ms(range_choice)

        if target_ms is None:
            return None

        _clear_screen()
        self._render_monitor_header(f"Home  ›  Watchlist  ›  {sym}  ›  Backfilling ({range_choice})")
        print(f"\n  {DIM}Source: {'Archive + REST' if params['use_archive_downloads'] else 'REST only'}  •  "
              f"Compression: {'gzip' if params['compress_history'] else 'plain JSON'}  •  "
              f"Press Ctrl+C to pause{RESET}\n")

        try:
            for iv in target_intervals:
                def _on_prog(p: Any) -> None:
                    earliest = time.strftime("%Y-%m-%d", time.gmtime(p.earliest_ts / 1000)) if p.earliest_ts else "-"
                    self._backfill_status = f"{sym} {iv} ({p.pct():.0f}%, {earliest})"
                    print(
                        f"\r  {BRIGHT_CYAN}{iv:<4}{RESET} {p.pct():5.1f}%  "
                        f"+{p.fetched_candles:,} candles  earliest={earliest}  "
                        f"[{p.source}]  weight={p.weight_used}   ",
                        end="",
                        flush=True,
                    )

                prog = backfill_symbol_history(
                    symbol=sym,
                    interval=iv,
                    market=market,
                    target_start_ms=target_ms,
                    cache_dir=self.cache_dir,
                    use_archive=params["use_archive_downloads"],
                    compress=params["compress_history"],
                    timeout=self.timeout,
                    proxy=self.proxy,
                    on_progress=_on_prog,
                )
                print()
                if prog.error:
                    print(f"  {RED}[ERROR] {iv}: {prog.error}{RESET}")
                else:
                    print(f"  {BRIGHT_GREEN}✓ {iv}: +{prog.fetched_candles:,} candles cached{RESET}")
        except KeyboardInterrupt:
            print(f"\n  {YELLOW}Backfill paused. Progress saved to manifest.json — run again to resume.{RESET}")
        finally:
            self._backfill_status = None
        _pause()
        return None

    def _submenu_coin_history(
        self,
        sym: str,
        breadcrumb_prefix: Optional[str] = None,
        back_label: Optional[str] = None,
    ) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            market = params["market"]
            intervals = params["intervals"]
            base_crumb = breadcrumb_prefix or f"Home  ›  Watchlist  ›  {sym}  ›  History"
            items = [
                ("backfill", f"Backfill History {DIM}›{RESET}", f"Fetch deep historical candles for {sym}"),
                ("repair_gaps", "Repair Gaps", f"Scan & heal time gaps and price anomalies for {sym}"),
                ("prune_history", f"Prune Old Chunks {DIM}›{RESET}", f"Delete {sym} chunks older than 30d / 90d / 1y"),
                ("clear_history", f"Clear History {DIM}›{RESET}", f"Delete all cached history files for {sym}"),
                ("back", "Back", back_label or f"Return to {sym}"),
            ]
            choice = self._select_menu(
                base_crumb,
                items,
                allow_back=True,
                initial_index=last,
                info_builder=lambda: self._symbol_history_info_lines(sym, market),
                subtitle=f"Inspect cached timeframes, backfill, prune, or repair {sym}",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)
            if choice == "backfill":
                res = self._action_coin_backfill(sym)
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "repair_gaps":
                _clear_screen()
                self._render_monitor_header(f"{base_crumb}  ›  Repair Gaps")
                print(f"\n  {DIM}Scanning {sym} across {len(intervals)} timeframe(s)...{RESET}")
                res = repair_watchlist_gaps(
                    symbols=[sym],
                    intervals=intervals,
                    market=market,
                    cache_dir=self.cache_dir,
                    cache_limit=params["cache_limit"],
                    timeout=self.timeout,
                    proxy=self.proxy,
                )
                print(f"  {DIM}Scanned files  :{RESET} {res['scanned_files']}")
                print(f"  {DIM}Time gaps      :{RESET} {res['gaps_found']}")
                print(f"  {DIM}Price anomalies:{RESET} {res.get('anomalies_found', 0)}")
                print(f"  {DIM}Files repaired :{RESET} {res['repaired_files']}")
                print(f"  {DIM}Candles healed :{RESET} {BRIGHT_GREEN}{res['healed_candles']}{RESET}")
                _pause()
            elif choice == "prune_history":
                prune_choice = self._select_menu(
                    f"{base_crumb}  ›  Prune",
                    [
                        ("30d", "Keep Last 30 Days", f"Delete {sym} chunks older than 30 days"),
                        ("90d", "Keep Last 90 Days", f"Delete {sym} chunks older than 90 days"),
                        ("1y", "Keep Last 1 Year", f"Delete {sym} chunks older than 1 year"),
                        ("back", "Back", ""),
                    ],
                    allow_back=True,
                )
                if prune_choice == "__EXIT__":
                    return "__EXIT__"
                if prune_choice and prune_choice != "back":
                    cutoff = resolve_history_target_ms(prune_choice)
                    if cutoff is not None:
                        res = prune_history_before(self.cache_dir, market=market, cutoff_ts=cutoff, symbols=[sym])
                        _clear_screen()
                        self._render_monitor_header(f"{base_crumb}  ›  Prune")
                        print(
                            f"\n  {GREEN}Removed {res['removed_chunks']} chunk(s), "
                            f"freed {format_bytes(res['freed_bytes'])}.{RESET}"
                        )
                        _pause()
            elif choice == "clear_history":
                confirm = self._select_menu(
                    f"{base_crumb}  ›  Clear",
                    [
                        ("no", "No, Keep History", f"Cancel and return to {sym} History"),
                        ("yes", f"Yes, Clear {sym} History", f"Delete all cached chunks for {sym} (keeps in watchlist)"),
                    ],
                    allow_back=True,
                )
                if confirm == "__EXIT__":
                    return "__EXIT__"
                if confirm != "yes":
                    continue
                sym_dir = Path(self.cache_dir) / market / sym
                if sym_dir.exists():
                    shutil.rmtree(sym_dir, ignore_errors=True)
                _clear_screen()
                self._render_monitor_header(f"{base_crumb}  ›  Cleared")
                print(f"\n  {BRIGHT_GREEN}Cleared cached history for:{RESET} {BOLD}{sym}{RESET}")
                _pause()

    def _submenu_coin_detail(self, sym: str) -> Optional[str]:
        last = 0
        while True:
            params = self._sync_params()
            market = params["market"]
            items = self._build_coin_detail_items(sym)
            choice = self._select_menu(
                f"Home  ›  Watchlist  ›  {sym}",
                lambda: self._build_coin_detail_items(sym),
                allow_back=True,
                initial_index=last,
                use_ui_refresh=True,
                subtitle=f"Manage cached history and watchlist status for {sym}",
            )
            if choice == "__EXIT__":
                return "__EXIT__"
            if choice is None or choice == "back":
                return None
            last = next((i for i, it in enumerate(items) if it[0] == choice), 0)

            if choice == "history":
                res = self._submenu_coin_history(sym)
                if res == "__EXIT__":
                    return "__EXIT__"
            elif choice == "remove_one":
                confirm = self._select_menu(
                    f"Home  ›  Watchlist  ›  {sym}  ›  Remove",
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
                        f"Home  ›  Watchlist  ›  {sym}  ›  Delete Cache",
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
                        self._render_monitor_header(f"Home  ›  Watchlist  ›  {sym}  ›  Removed")
                        print(f"\n  {BRIGHT_GREEN}Removed from watchlist:{RESET} {BOLD}{sym}{RESET}")
                        print(f"  {GREEN}Deleted cache:{RESET} {sym_dir}")
                        _pause()
                else:
                    _clear_screen()
                    self._render_monitor_header(f"Home  ›  Watchlist  ›  {sym}  ›  Removed")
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
        scroll_y = 0
        follow_focus = False
        cache_signature = None
        cache_rows: Dict[str, Any] = {}
        daemon_ticks: Dict[str, Any] = {}
        cache_repairs: List[str] = []
        cache_repair_errors: Dict[str, str] = {}
        live_ticks: Dict[str, Any] = {}
        status_lines: List[str] = []
        next_cache_refresh = 0.0
        last_render_at = 0.0
        min_frame_interval = 0.10
        from contextlib import nullcontext
        existing_listener = getattr(self, "_live_listener", None)
        listener_cm = nullcontext(existing_listener) if existing_listener is not None else watchlist_listener(self.cache_dir)
        with listener_cm as listener, _TtyNoEcho() as tty_guard:
            while True:
                self._drain_ui_wake()
                params = self._sync_params()
                signature = (params["market"], params["symbols"], params["intervals"], params["cache_ratio"])
                now = time.monotonic()
                bg_snap = self.bg.status_dict() if self.bg.running else None
                live_repairs_changed = bg_snap is not None and (
                    bg_snap.get("cache_repairs", []) != cache_repairs
                    or bg_snap.get("cache_repair_errors", {}) != cache_repair_errors
                )
                if signature != cache_signature or now >= next_cache_refresh or live_repairs_changed:
                    cache_rows = self._watchlist_cache_rows(params)
                    daemon_status = read_daemon_live_status(self.cache_dir) or {}
                    daemon_ticks = daemon_status.get("live_ticks", {})
                    ws_status = bg_snap if bg_snap is not None else daemon_status.get("ws", {})
                    cache_repairs = ws_status.get("cache_repairs", [])
                    cache_repair_errors = ws_status.get("cache_repair_errors", {})
                    cache_signature = signature
                    next_cache_refresh = now + 1.0
                if listener is not None:
                    live_msgs = read_watchlist_ticks(listener, live_ticks)
                    if live_msgs is not None:
                        self._daemon_live_msgs = max(int(getattr(self, "_daemon_live_msgs", 0) or 0), live_msgs)
                monitor_lines = self._monitor_lines(refresh_config=self._ui_refresh_config())
                if self.bg.running:
                    ticks = self.bg.live_ticks_snapshot()
                else:
                    ticks = dict(daemon_ticks)
                    for key, tick in live_ticks.items():
                        if tick["updated_at_ms"] >= ticks.get(key, {}).get("updated_at_ms", 0):
                            ticks[key] = tick
                _, term_rows = self._term_size()
                frame_buf = io.StringIO()
                with contextlib.redirect_stdout(frame_buf):
                    symbols = self._render_watchlist_table(
                        selected_idx=selected_idx, params=params, cache_rows=cache_rows, live_ticks=ticks,
                        monitor_lines=monitor_lines, cache_repairs=cache_repairs,
                        cache_repair_errors=cache_repair_errors, show_overview=True,
                    )
                last_render_at = time.monotonic()
                total_rows = max(1, len(symbols))
                selected_idx = max(0, min(selected_idx, total_rows - 1))
                eol = "\x1b[K" if _C.ENABLED else ""
                actions_line = f"  {self._format_key_hints(('a', 'Add Coin'), ('o', 'Options'))}"
                hint_line = f"  {self._format_key_hints(('↑/↓', 'Select'), ('Enter', 'Open'), ('1-9', 'Quick Pick'), ('Esc/b', 'Back'))}"
                frame_lines = frame_buf.getvalue().splitlines()
                if symbols and follow_focus:
                    focus_line = max(0, len(frame_lines) - len(symbols) + selected_idx)
                    scroll_y = self._ensure_line_visible(scroll_y, focus_line, term_rows)
                    follow_focus = False
                frame_lines.extend([eol, f"{actions_line}{eol}", f"{hint_line}{eol}"])
                last_term_size, scroll_y = self._write_live_frame(frame_lines, last_term_size, scroll_y=scroll_y)
                try:
                    cooldown_left = max(0.0, (last_render_at + min_frame_interval) - time.monotonic())
                    key = _wait_key_timeout(cooldown_left, keep_tty_mode=True) if cooldown_left > 0 else None
                    if key is None and not self._wake_event.is_set():
                        key = _wait_key_timeout(
                            max(0.0, next_cache_refresh - time.monotonic()),
                            wake_fd=self._wake_r_fd,
                            wake_event=self._wake_event,
                            keep_tty_mode=True,
                            wake_socket=listener,
                        )
                except (KeyboardInterrupt, EOFError):
                    break
                if key is None:
                    continue
                if key in ("r", "R"):
                    next_cache_refresh = 0.0
                    continue
                new_scroll = self._apply_scroll_key(key, scroll_y, term_rows)
                if new_scroll is not None:
                    scroll_y = new_scroll
                    continue
                if key in ("UP", "k", "K"):
                    selected_idx = (selected_idx - 1) % total_rows
                    follow_focus = True
                elif key in ("DOWN", "j", "J"):
                    selected_idx = (selected_idx + 1) % total_rows
                    follow_focus = True
                elif key in ("a", "A", "+"):
                    tty_guard.restore()
                    self._action_add_coins()
                    tty_guard.enable()
                    _clear_screen()
                elif key in ("o", "O"):
                    tty_guard.restore()
                    res = self._submenu_watchlist_change()
                    tty_guard.enable()
                    _clear_screen()
                    if res == "__EXIT__":
                        break
                elif key == "ENTER":
                    tty_guard.restore()
                    if not symbols:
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
        self._render_monitor_header("Home  ›  Watchlist  ›  Add Coin(s)")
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
