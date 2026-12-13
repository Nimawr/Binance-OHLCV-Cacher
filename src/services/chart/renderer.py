"""Pure-Python TradingView Dark Mode candlestick PNG chart renderer (zero dependencies)."""

from __future__ import annotations

import math
import struct
import zlib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .font import FONT_5X7, text_width

RGB = Tuple[int, int, int]

# Pure Dark palette (neutral dark charcoal, no navy tint)
BG_COLOR: RGB = (13, 14, 17)          # #0d0e11
GRID_COLOR: RGB = (27, 29, 34)        # #1b1d22
BORDER_COLOR: RGB = (42, 45, 52)      # #2a2d34
TEXT_PRIMARY: RGB = (230, 232, 236)   # #e6e8ec
TEXT_AXIS: RGB = (142, 148, 158)      # #8e949e
TEXT_MUTED: RGB = (108, 114, 124)     # #6c727c
UP_COLOR: RGB = (38, 166, 154)        # #26a69a
DOWN_COLOR: RGB = (239, 83, 80)       # #ef5350
BADGE_TEXT: RGB = (255, 255, 255)

RSI_COLOR: RGB = (186, 104, 200)      # #ba68c8
RSI_BAND_COLOR: RGB = (126, 87, 194)  # #7e57c2
MACD_LINE_COLOR: RGB = (41, 98, 255)  # #2962ff
MACD_SIG_COLOR: RGB = (255, 152, 0)   # #ff9800

OVERLAY_PALETTE: Tuple[RGB, ...] = (
    (41, 98, 255),    # TradingView Blue
    (255, 152, 0),    # Orange
    (171, 71, 188),   # Purple
    (0, 188, 212),    # Cyan
    (255, 235, 59),   # Yellow
    (233, 30, 99),    # Pink
)

NAMED_COLORS: Dict[str, RGB] = {
    "green": UP_COLOR,
    "red": DOWN_COLOR,
    "blue": (41, 98, 255),
    "orange": (255, 152, 0),
    "yellow": (245, 197, 66),
    "purple": (186, 104, 200),
    "cyan": (0, 188, 212),
    "pink": (236, 72, 153),
    "white": (226, 232, 240),
    "gray": (138, 148, 166),
    "grey": (138, 148, 166),
}


def resolve_level_color(color: Optional[str], label: str = "") -> RGB:
    """Resolve a named color or #RRGGBB hex string, with smart defaults based on label."""
    if color:
        c = color.strip().lower()
        if c in NAMED_COLORS:
            return NAMED_COLORS[c]
        if c.startswith("#") and len(c) == 7:
            try:
                return (int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16))
            except ValueError:
                pass
    lbl = label.strip().upper()
    if any(k in lbl for k in ("TP", "TARGET", "SUP", "LONG", "BUY")):
        return UP_COLOR
    if any(k in lbl for k in ("SL", "STOP", "RES", "SHORT", "SELL")):
        return DOWN_COLOR
    if any(k in lbl for k in ("ENTRY", "ENT", "OPEN")):
        return NAMED_COLORS["blue"]
    return NAMED_COLORS["yellow"]


class _Canvas:
    """Fast RGB framebuffer with alpha-blended rectangles, AA lines, and bitmap text."""

    def __init__(self, width: int, height: int, bg: RGB = BG_COLOR) -> None:
        self.width = width
        self.height = height
        row = bytes(bg) * width
        self.buf = bytearray(row * height)

    def blend_pixel(self, x: int, y: int, color: RGB, alpha: float) -> None:
        if alpha <= 0.0 or x < 0 or x >= self.width or y < 0 or y >= self.height:
            return
        idx = (y * self.width + x) * 3
        buf = self.buf
        if alpha >= 1.0:
            buf[idx] = color[0]
            buf[idx + 1] = color[1]
            buf[idx + 2] = color[2]
            return
        inv = 1.0 - alpha
        buf[idx] = int(buf[idx] * inv + color[0] * alpha)
        buf[idx + 1] = int(buf[idx + 1] * inv + color[1] * alpha)
        buf[idx + 2] = int(buf[idx + 2] * inv + color[2] * alpha)

    def fill_rect(self, x0: int, y0: int, x1: int, y1: int, color: RGB) -> None:
        w = self.width
        h = self.height
        x0 = max(0, x0)
        y0 = max(0, y0)
        x1 = min(w, x1)
        y1 = min(h, y1)
        if x0 >= x1 or y0 >= y1:
            return
        span = bytes(color) * (x1 - x0)
        stride = w * 3
        row_start = x0 * 3
        row_end = x1 * 3
        buf = self.buf
        for y in range(y0, y1):
            base = y * stride
            buf[base + row_start : base + row_end] = span

    def blend_rect(self, x0: int, y0: int, x1: int, y1: int, color: RGB, alpha: float) -> None:
        if alpha >= 1.0:
            self.fill_rect(x0, y0, x1, y1, color)
            return
        if alpha <= 0.0:
            return
        w = self.width
        h = self.height
        x0 = max(0, x0)
        y0 = max(0, y0)
        x1 = min(w, x1)
        y1 = min(h, y1)
        if x0 >= x1 or y0 >= y1:
            return
        inv = 1.0 - alpha
        cr, cg, cb = color[0] * alpha, color[1] * alpha, color[2] * alpha
        r_lut = bytes(int(i * inv + cr) for i in range(256))
        g_lut = bytes(int(i * inv + cg) for i in range(256))
        b_lut = bytes(int(i * inv + cb) for i in range(256))
        stride = w * 3
        row_start = x0 * 3
        row_end = x1 * 3
        buf = self.buf
        for y in range(y0, y1):
            s = y * stride + row_start
            e = y * stride + row_end
            buf[s:e:3] = buf[s:e:3].translate(r_lut)
            buf[s + 1 : e : 3] = buf[s + 1 : e : 3].translate(g_lut)
            buf[s + 2 : e : 3] = buf[s + 2 : e : 3].translate(b_lut)

    def hline(self, x0: int, x1: int, y: int, color: RGB, dash: int = 0, gap: int = 0) -> None:
        if y < 0 or y >= self.height:
            return
        x0 = max(0, x0)
        x1 = min(self.width, x1)
        if x0 >= x1:
            return
        if dash <= 0:
            self.fill_rect(x0, y, x1, y + 1, color)
            return
        step = dash + max(1, gap)
        x = x0
        while x < x1:
            end = min(x1, x + dash)
            self.fill_rect(x, y, end, y + 1, color)
            x += step

    def vline(self, x: int, y0: int, y1: int, color: RGB) -> None:
        if x < 0 or x >= self.width:
            return
        self.fill_rect(x, y0, x + 1, y1, color)

    def draw_line_aa(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        color: RGB,
        clip_y0: int = 0,
        clip_y1: int = 10000,
        clip_x0: int = 0,
        clip_x1: int = 10000,
        opacity: float = 1.0,
    ) -> None:
        """Draw a smooth anti-aliased line segment (Xiaolin Wu algorithm) with rectangular clipping and opacity."""
        op = max(0.0, min(1.0, float(opacity)))
        if op <= 0.0:
            return
        steep = abs(y1 - y0) > abs(x1 - x0)
        if steep:
            x0, y0 = y0, x0
            x1, y1 = y1, x1
        if x0 > x1:
            x0, x1 = x1, x0
            y0, y1 = y1, y0

        dx = x1 - x0
        dy = y1 - y0
        gradient = (dy / dx) if dx != 0.0 else 0.0

        def _plot(px: int, py: int, c: float) -> None:
            if steep:
                px, py = py, px
            if clip_x0 <= px < clip_x1 and clip_y0 <= py < clip_y1:
                self.blend_pixel(px, py, color, c * op)

        # First endpoint
        xend = round(x0)
        yend = y0 + gradient * (xend - x0)
        xgap = 1.0 - ((x0 + 0.5) - math.floor(x0 + 0.5))
        xpxl1 = int(xend)
        ypxl1 = int(math.floor(yend))
        frac = yend - math.floor(yend)
        _plot(xpxl1, ypxl1, (1.0 - frac) * xgap)
        _plot(xpxl1, ypxl1 + 1, frac * xgap)
        intery = yend + gradient

        # Second endpoint
        xend2 = round(x1)
        yend2 = y1 + gradient * (xend2 - x1)
        xgap2 = (x1 + 0.5) - math.floor(x1 + 0.5)
        xpxl2 = int(xend2)
        ypxl2 = int(math.floor(yend2))
        frac2 = yend2 - math.floor(yend2)
        _plot(xpxl2, ypxl2, (1.0 - frac2) * xgap2)
        _plot(xpxl2, ypxl2 + 1, frac2 * xgap2)

        for x in range(xpxl1 + 1, xpxl2):
            iy = int(math.floor(intery))
            f = intery - iy
            _plot(x, iy, 1.0 - f)
            _plot(x, iy + 1, f)
            intery += gradient

    def draw_dashed_line_aa(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        color: RGB,
        *,
        dash: float = 8.0,
        gap: float = 5.0,
        bold: bool = True,
        opacity: float = 1.0,
        clip_x0: int = 0,
        clip_x1: int = 10000,
        clip_y0: int = 0,
        clip_y1: int = 10000,
    ) -> None:
        dist = math.hypot(x1 - x0, y1 - y0)
        if dist <= 0.5:
            return
        ux = (x1 - x0) / dist
        uy = (y1 - y0) / dist
        pos = 0.0
        step = dash + max(1.0, gap)
        while pos < dist:
            seg_end = min(dist, pos + dash)
            sx0 = x0 + ux * pos
            sy0 = y0 + uy * pos
            sx1 = x0 + ux * seg_end
            sy1 = y0 + uy * seg_end
            self.draw_line_aa(sx0, sy0, sx1, sy1, color, clip_y0=clip_y0, clip_y1=clip_y1, clip_x0=clip_x0, clip_x1=clip_x1, opacity=opacity)
            if bold:
                self.draw_line_aa(sx0, sy0 + 0.85, sx1, sy1 + 0.85, color, clip_y0=clip_y0, clip_y1=clip_y1, clip_x0=clip_x0, clip_x1=clip_x1, opacity=opacity)
            pos += step

    def draw_polyline(
        self,
        points: Sequence[Tuple[float, float]],
        color: RGB,
        clip_y0: int,
        clip_y1: int,
        bold: bool = True,
    ) -> None:
        if len(points) < 2:
            return
        for i in range(len(points) - 1):
            x0, y0 = points[i]
            x1, y1 = points[i + 1]
            self.draw_line_aa(x0, y0, x1, y1, color, clip_y0=clip_y0, clip_y1=clip_y1)
            if bold:
                self.draw_line_aa(x0, y0 + 0.85, x1, y1 + 0.85, color, clip_y0=clip_y0, clip_y1=clip_y1)

    def draw_text(self, x: int, y: int, text: str, color: RGB, scale: int = 1) -> int:
        cx = x
        step_x = 6 * scale
        for ch in text:
            glyph = FONT_5X7.get(ch) or FONT_5X7.get(ch.upper()) or FONT_5X7[" "]
            for row_idx, bits in enumerate(glyph):
                if bits == 0:
                    continue
                py = y + row_idx * scale
                for col_idx in range(5):
                    if bits & (1 << (4 - col_idx)):
                        px = cx + col_idx * scale
                        self.fill_rect(px, py, px + scale, py + scale, color)
            cx += step_x
        return cx

    def to_png_bytes(self) -> bytes:
        w = self.width
        h = self.height
        stride = w * 3
        raw = bytearray((stride + 1) * h)
        buf = self.buf
        for y in range(h):
            dst = y * (stride + 1)
            raw[dst] = 0
            src = y * stride
            raw[dst + 1 : dst + 1 + stride] = buf[src : src + stride]

        compressed = zlib.compress(raw, level=3)

        def _chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

        ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", compressed)
            + _chunk(b"IEND", b"")
        )


def _detect_precision(price: float) -> int:
    p = abs(price)
    if p <= 0:
        return 2
    if p >= 1000:
        return 2
    if p >= 10:
        return 3
    if p >= 1:
        return 4
    if p >= 0.01:
        return 5
    if p >= 0.0001:
        return 6
    return 8


def _nice_price_ticks(low: float, high: float, target_ticks: int = 8) -> List[float]:
    span = high - low
    if span <= 0:
        return [low]
    raw_step = span / max(2, target_ticks)
    mag = 10 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.0:
        nice = 1.0
    elif norm <= 2.0:
        nice = 2.0
    elif norm <= 2.5:
        nice = 2.5
    elif norm <= 5.0:
        nice = 5.0
    else:
        nice = 10.0
    step = nice * mag
    first = math.ceil(low / step) * step
    ticks: List[float] = []
    val = first
    while val <= high + step * 1e-6 and len(ticks) < 30:
        ticks.append(val)
        val += step
    return ticks


def _fmt_time_label(ts_ms: int, span_ms: int, prev_day: str) -> Tuple[str, str]:
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    day_key = dt.strftime("%Y-%m-%d")
    if span_ms >= 14 * 86_400_000:
        return dt.strftime("%b %d"), day_key
    if span_ms >= 86_400_000:
        if day_key != prev_day:
            return dt.strftime("%b %d"), day_key
        return dt.strftime("%H:%M"), day_key
    return dt.strftime("%H:%M"), day_key


def _clip_segment(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> Optional[Tuple[float, float, float, float]]:
    """Clip a 2D line segment to [xmin, xmax] x [ymin, ymax] using Liang-Barsky."""
    dx = x1 - x0
    dy = y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x0 - xmin),
        (dx, xmax - x0),
        (-dy, y0 - ymin),
        (dy, ymax - y0),
    ):
        if p == 0.0:
            if q < 0.0:
                return None
        else:
            t = q / p
            if p < 0.0:
                if t > t1:
                    return None
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return None
                if t < t1:
                    t1 = t
    return (x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy)


def _last_non_none(values: Sequence[Optional[float]]) -> Optional[float]:
    for v in reversed(values):
        if v is not None:
            return float(v)
    return None


SUB_PANE_HEIGHT = 170


def _render_candlestick_canvas(
    candles: Sequence[Dict[str, Any]],
    *,
    symbol: str,
    interval: str,
    market: str = "futures",
    width: int = 1280,
    height: int = 720,
    overlays: Optional[Sequence[Dict[str, Any]]] = None,
    rsi_series: Optional[Dict[str, Any]] = None,
    macd_series: Optional[Dict[str, Any]] = None,
    show_volume: bool = False,
    levels: Optional[Sequence[Dict[str, Any]]] = None,
    positions: Optional[Sequence[Dict[str, Any]]] = None,
    trendlines: Optional[Sequence[Dict[str, Any]]] = None,
    fibs: Optional[Sequence[Dict[str, Any]]] = None,
    boxes: Optional[Sequence[Dict[str, Any]]] = None,
    right_offset: Optional[int] = None,
    gap_before: Sequence[int] = (),
) -> _Canvas:
    """Render a TradingView-style dark-mode candlestick chart into a _Canvas."""
    if not candles:
        raise ValueError("Cannot render chart with empty candles.")

    width = max(640, min(1920, int(width)))
    base_height = max(360, min(1080, int(height)))

    has_overlays = bool(overlays)
    has_rsi = bool(rsi_series and rsi_series.get("values"))
    has_macd = bool(macd_series and macd_series.get("macd"))
    sub_count = (1 if has_rsi else 0) + (1 if has_macd else 0)
    sub_pane_h = SUB_PANE_HEIGHT if sub_count > 0 else 0
    total_height = base_height + sub_count * sub_pane_h

    canvas = _Canvas(width, total_height, BG_COLOR)

    # Price bounds including any active overlay values so lines never clip off-chart
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    p_max = max(highs)
    p_min = min(lows)
    if has_overlays and overlays:
        for ov in overlays:
            for val in ov.get("values", []):
                if val is not None:
                    fv = float(val)
                    if fv > p_max:
                        p_max = fv
                    if fv < p_min:
                        p_min = fv
    if levels:
        for lv in levels:
            lp = lv.get("price")
            if lp is not None:
                fv = float(lp)
                if fv > p_max:
                    p_max = fv
                if fv < p_min:
                    p_min = fv
    if positions:
        for pos in positions:
            for k in ("entry", "sl", "target"):
                val = pos.get(k)
                if val is not None:
                    fv = float(val)
                    if fv > p_max:
                        p_max = fv
                    if fv < p_min:
                        p_min = fv

    if p_max <= p_min:
        pad = max(abs(p_max) * 0.01, 1e-6)
        p_max += pad
        p_min -= pad
    else:
        pad = (p_max - p_min) * 0.07
        p_max += pad
        p_min -= pad

    last_candle = candles[-1]
    last_close = float(last_candle["close"])
    last_open = float(last_candle["open"])
    prec = _detect_precision(last_close)

    # Vertical pane layout
    top_pad = 64 if has_overlays else 44
    left_pad = 14
    sample_lbl = f"{p_max:.{prec}f}"
    right_axis_w = max(108, text_width(sample_lbl, scale=2) + 22)
    bottom_axis_h = 34
    plot_x0 = left_pad
    plot_x1 = width - right_axis_w
    plot_w = plot_x1 - plot_x0

    usable_h = total_height - bottom_axis_h
    main_y0 = top_pad
    main_y1 = base_height - bottom_axis_h

    # Reserve bottom 18% of main pane for volume when enabled
    if show_volume:
        vol_h = max(36, int((main_y1 - main_y0) * 0.18))
        price_y1 = main_y1 - vol_h - 4
    else:
        vol_h = 0
        price_y1 = main_y1
    price_h = max(40, price_y1 - main_y0)

    def price_to_y(p: float) -> float:
        ratio = (p_max - p) / (p_max - p_min)
        return main_y0 + ratio * price_h

    # Candle horizontal spacing with configurable TradingView right offset
    n = len(candles)
    if right_offset is None:
        right_slots = max(2, min(5, n // 20 + 2))
        if positions:
            for pos in positions:
                end_i = pos.get("end_idx")
                if isinstance(end_i, (int, float)) and end_i >= n:
                    right_slots = max(right_slots, min(50, int(end_i - n + 3)))
    else:
        right_slots = max(0, min(50, int(right_offset)))
    slot_w = plot_w / float(n + right_slots)
    body_w = max(1, int(math.floor(slot_w * 0.72)))
    if body_w % 2 == 0 and body_w > 2:
        body_w -= 1

    def idx_to_cx(idx: int) -> float:
        return plot_x0 + (idx + 0.5) * slot_w

    # Vertical grid across all panes + bottom time axis labels
    first_ts = int(candles[0]["timestamp"])
    last_ts = int(candles[-1]["timestamp"])
    span_ms = max(0, last_ts - first_ts)
    target_x_ticks = max(4, min(9, plot_w // 140))
    step_idx = max(1, n // target_x_ticks)
    last_label_right = -100
    prev_day = ""
    for idx in range(0, n, step_idx):
        cx = int(round(idx_to_cx(idx)))
        canvas.vline(cx, main_y0, usable_h, GRID_COLOR)
        lbl, day_key = _fmt_time_label(int(candles[idx]["timestamp"]), span_ms, prev_day)
        tw = text_width(lbl, scale=2)
        lx = max(plot_x0, min(plot_x1 - tw, cx - tw // 2))
        if lx >= last_label_right + 16:
            canvas.draw_text(lx, usable_h + 10, lbl, TEXT_AXIS, scale=2)
            last_label_right = lx + tw
            prev_day = day_key

    for idx in gap_before:
        cx = plot_x0 + idx * slot_w
        canvas.draw_dashed_line_aa(cx, main_y0, cx, usable_h, TEXT_AXIS, dash=4.0, gap=4.0)

    # Horizontal grid + right price axis ticks (main pane)
    ticks = _nice_price_ticks(p_min, p_max, target_ticks=max(4, price_h // 72))
    for tick in ticks:
        y = int(round(price_to_y(tick)))
        if main_y0 <= y <= price_y1:
            canvas.hline(plot_x0, plot_x1, y, GRID_COLOR)
            lbl = f"{tick:.{prec}f}"
            canvas.draw_text(plot_x1 + 8, y - 6, lbl, TEXT_AXIS, scale=2)

    # Optional Volume Histogram (bottom of main pane)
    if show_volume and vol_h > 0:
        vols = [max(0.0, float(c.get("volume", 0.0))) for c in candles]
        v_max = max(vols) if vols else 0.0
        if v_max > 0.0:
            half_w = body_w // 2
            for idx, c in enumerate(candles):
                v = vols[idx]
                if v <= 0.0:
                    continue
                bar_h = max(1, int(round((v / v_max) * vol_h)))
                cx = int(round(idx_to_cx(idx)))
                is_up = float(c["close"]) >= float(c["open"])
                v_col = UP_COLOR if is_up else DOWN_COLOR
                canvas.blend_rect(cx - half_w, main_y1 - bar_h, cx - half_w + body_w, main_y1, v_col, 0.36)

    # Draw Generic Boxes (Order Blocks, FVGs, Supply/Demand Zones) behind candlesticks
    if boxes:
        for bx in boxes:
            p_top = max(float(bx["top"]), float(bx["bottom"]))
            p_bot = min(float(bx["top"]), float(bx["bottom"]))
            si = float(bx["start_idx"])
            ei = float(bx.get("end_idx", si + 10))
            if ei < si:
                si, ei = ei, si
            extend_right = bool(bx.get("extend_right", False))
            label_txt = str(bx.get("label") or "").strip()
            col = resolve_level_color(bx.get("color") or "blue", label_txt)
            fill_op = max(0.0, min(0.65, float(bx.get("opacity", 0.14))))
            border_style = str(bx.get("border") or "solid").strip().lower()
            border_op = max(0.0, min(1.0, float(bx.get("border_opacity", 0.45))))

            x0 = max(plot_x0, min(plot_x1 - 4, int(round(plot_x0 + si * slot_w))))
            x1 = plot_x1 if extend_right else max(x0 + 4, min(plot_x1, int(round(plot_x0 + (ei + 1.0) * slot_w))))
            y0 = max(main_y0, min(price_y1, int(round(price_to_y(p_top)))))
            y1 = max(main_y0, min(price_y1, int(round(price_to_y(p_bot)))))
            if y1 <= y0:
                y1 = min(price_y1, y0 + 2)

            if fill_op > 0.0:
                canvas.blend_rect(x0, y0, x1, y1, col, fill_op)

            if border_style != "none" and border_op > 0.0:
                if border_style == "dashed":
                    canvas.draw_dashed_line_aa(x0, y0, x1, y0, col, dash=5.0, gap=4.0, bold=False, opacity=border_op, clip_x0=plot_x0, clip_x1=plot_x1, clip_y0=main_y0, clip_y1=price_y1 + 1)
                    canvas.draw_dashed_line_aa(x0, y1, x1, y1, col, dash=5.0, gap=4.0, bold=False, opacity=border_op, clip_x0=plot_x0, clip_x1=plot_x1, clip_y0=main_y0, clip_y1=price_y1 + 1)
                    canvas.draw_dashed_line_aa(x0, y0, x0, y1, col, dash=5.0, gap=4.0, bold=False, opacity=border_op, clip_x0=plot_x0, clip_x1=plot_x1, clip_y0=main_y0, clip_y1=price_y1 + 1)
                    if not extend_right:
                        canvas.draw_dashed_line_aa(x1, y0, x1, y1, col, dash=5.0, gap=4.0, bold=False, opacity=border_op, clip_x0=plot_x0, clip_x1=plot_x1, clip_y0=main_y0, clip_y1=price_y1 + 1)
                else:
                    canvas.blend_rect(x0, y0, x1, y0 + 1, col, border_op)
                    canvas.blend_rect(x0, y1 - 1, x1, y1, col, border_op)
                    canvas.blend_rect(x0, y0, x0 + 1, y1, col, border_op)
                    if not extend_right:
                        canvas.blend_rect(x1 - 1, y0, x1, y1, col, border_op)

            if label_txt:
                tw = text_width(label_txt, scale=1)
                lx = max(x0 + 5, min(plot_x1 - tw - 5, x0 + 5))
                ly = y0 + 4 if (y1 - y0) >= 16 else max(main_y0 + 3, y0 - 10)
                canvas.draw_text(lx, ly, label_txt, col, scale=1)

    # Draw Fibonacci Retracements (behind candlesticks so candles remain crisp)
    if fibs:
        def _fib_color(ratio: float) -> RGB:
            r = round(ratio, 3)
            if r in (0.0, 1.0):
                return (130, 136, 148)
            if abs(r - 0.236) < 0.01:
                return DOWN_COLOR
            if abs(r - 0.382) < 0.01:
                return (255, 152, 0)
            if abs(r - 0.5) < 0.01:
                return UP_COLOR
            if abs(r - 0.618) < 0.01:
                return (0, 188, 212)
            if abs(r - 0.786) < 0.01:
                return (41, 98, 255)
            return (186, 104, 200)

        for fib in fibs:
            sp = float(fib["start_price"])
            ep = float(fib["end_price"])
            si = float(fib["start_idx"])
            ei = float(fib["end_idx"])
            ratios = sorted(float(r) for r in fib.get("levels", [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0]))
            fill_op = max(0.0, min(0.35, float(fib.get("opacity", 0.07))))
            line_op = max(0.15, min(1.0, float(fib.get("line_opacity", 0.55))))
            extend_right = bool(fib.get("extend_right", True))

            fx0 = max(plot_x0, min(plot_x1 - 4, int(round(idx_to_cx(min(si, ei))))))
            fx1 = plot_x1 if extend_right else max(fx0 + 10, min(plot_x1, int(round(idx_to_cx(max(si, ei))))))

            # Subtle dashed anchor connecting swing start -> swing end
            canvas.draw_dashed_line_aa(
                idx_to_cx(si), price_to_y(sp), idx_to_cx(ei), price_to_y(ep),
                (142, 148, 158),
                dash=5.0, gap=5.0, bold=False, opacity=0.45,
                clip_x0=plot_x0, clip_x1=plot_x1, clip_y0=main_y0, clip_y1=price_y1 + 1,
            )

            # Level price formula: TradingView retracement from end_price back toward start_price
            # ratio=0 -> end_price, ratio=1 -> start_price
            lvl_rows: List[Tuple[float, float, int, RGB]] = []
            for r in ratios:
                lp = ep - (ep - sp) * r
                yl = int(round(price_to_y(lp)))
                lvl_rows.append((r, lp, yl, _fib_color(r)))

            # Translucent bands between consecutive levels
            for i in range(len(lvl_rows) - 1):
                _, _, y_a, col_a = lvl_rows[i]
                _, _, y_b, _ = lvl_rows[i + 1]
                b_top = max(main_y0, min(y_a, y_b))
                b_bot = min(price_y1, max(y_a, y_b))
                if b_bot > b_top and fill_op > 0.0:
                    canvas.blend_rect(fx0, b_top, fx1, b_bot, col_a, fill_op)

            # Horizontal lines + compact scale=1 ratio & price labels
            for r, lp, yl, col in lvl_rows:
                if main_y0 <= yl <= price_y1:
                    canvas.blend_rect(fx0, yl, fx1, yl + 1, col, line_op)
                    r_str = f"{r:g}"
                    lbl = f"{r_str} ({lp:.{prec}f})"
                    tw = text_width(lbl, scale=1)
                    lx = min(fx1 - tw - 4, fx0 + 6)
                    ly = yl - 10 if yl - 11 >= main_y0 else yl + 3
                    canvas.draw_text(lx, ly, lbl, col, scale=1)

    # Draw Long / Short Position Boxes (TradingView Risk/Reward tool)
    if positions:
        yellow = NAMED_COLORS["yellow"]
        for pos in positions:
            entry_p = float(pos["entry"])
            sl_p = float(pos["sl"])
            tp_p = float(pos["target"])
            start_i = float(pos.get("start_idx", n - 1))
            end_i = float(pos.get("end_idx", start_i + 12))
            if end_i < start_i:
                start_i, end_i = end_i, start_i

            bx0 = max(plot_x0, min(plot_x1 - 4, int(round(plot_x0 + start_i * slot_w))))
            bx1 = max(bx0 + 6, min(plot_x1, int(round(plot_x0 + (end_i + 1.0) * slot_w))))

            y_ent = int(round(price_to_y(entry_p)))
            y_sl = int(round(price_to_y(sl_p)))
            y_tp = int(round(price_to_y(tp_p)))

            # Reward zone (entry <-> target): subtle translucent green + soft green edge
            tp_top = max(main_y0, min(y_ent, y_tp))
            tp_bot = min(price_y1, max(y_ent, y_tp))
            if tp_bot > tp_top:
                canvas.blend_rect(bx0, tp_top, bx1, tp_bot, UP_COLOR, 0.13)
            if main_y0 <= y_tp <= price_y1:
                canvas.blend_rect(bx0, y_tp, bx1, y_tp + 1, UP_COLOR, 0.35)

            # Risk zone (entry <-> sl): subtle translucent red + soft red edge
            sl_top = max(main_y0, min(y_ent, y_sl))
            sl_bot = min(price_y1, max(y_ent, y_sl))
            if sl_bot > sl_top:
                canvas.blend_rect(bx0, sl_top, bx1, sl_bot, DOWN_COLOR, 0.13)
            if main_y0 <= y_sl <= price_y1:
                canvas.blend_rect(bx0, y_sl, bx1, y_sl + 1, DOWN_COLOR, 0.35)

            # Entry line: subtle 1px translucent yellow
            if main_y0 <= y_ent <= price_y1:
                canvas.blend_rect(bx0, y_ent, bx1, y_ent + 1, yellow, 0.65)

            # Right-axis price badges for TP, SL, and Entry
            for p_val, y_val, col in (
                (tp_p, y_tp, UP_COLOR),
                (sl_p, y_sl, DOWN_COLOR),
                (entry_p, y_ent, yellow),
            ):
                if main_y0 <= y_val <= price_y1:
                    by = max(main_y0 + 10, min(price_y1 - 10, y_val))
                    canvas.fill_rect(plot_x1 + 1, by - 10, width - 2, by + 10, col)
                    fg = (15, 19, 26) if (col[0] * 0.299 + col[1] * 0.587 + col[2] * 0.114) > 165 else BADGE_TEXT
                    canvas.draw_text(plot_x1 + 8, by - 6, f"{p_val:.{prec}f}", fg, scale=2)

            # Compact scale=1 summary label neatly OUTSIDE on the SL side (above SL for shorts, below SL for longs)
            sl_is_above = y_sl < y_ent
            risk_abs = abs(entry_p - sl_p)
            reward_abs = abs(tp_p - entry_p)
            rr = (reward_abs / risk_abs) if risk_abs > 0 else 0.0
            tp_pct = (reward_abs / entry_p * 100.0) if entry_p > 0 else 0.0
            sl_pct = (risk_abs / entry_p * 100.0) if entry_p > 0 else 0.0
            side_tag = str(pos.get("label") or ("LONG" if pos.get("type") == "long" else "SHORT")).upper()

            parts: List[Tuple[str, RGB]] = [
                (f"{side_tag} R:R {rr:.2f}" if rr > 0 else side_tag, yellow),
                (f"  TP +{tp_pct:.1f}%", UP_COLOR),
                (f"  SL -{sl_pct:.1f}%", DOWN_COLOR),
            ]
            total_tw = sum(text_width(t, scale=1) for t, _ in parts)
            lx = max(plot_x0 + 4, min(plot_x1 - total_tw - 6, bx0))
            if sl_is_above:
                ly = sl_top - 12 if sl_top - 14 >= main_y0 else sl_top + 4
            else:
                ly = sl_bot + 5 if sl_bot + 14 <= price_y1 else max(main_y0 + 4, sl_bot - 11)
            canvas.blend_rect(lx - 3, ly - 2, lx + total_tw + 3, ly + 9, BG_COLOR, 0.85)
            cx_lbl = lx
            for txt, col in parts:
                cx_lbl = canvas.draw_text(cx_lbl, ly, txt, col, scale=1)

    # Draw Candlesticks
    half_w = body_w // 2
    for idx, c in enumerate(candles):
        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        color = UP_COLOR if cl >= o else DOWN_COLOR

        cx = int(round(idx_to_cx(idx)))
        y_h = int(round(price_to_y(h)))
        y_l = int(round(price_to_y(l)))
        y_o = int(round(price_to_y(o)))
        y_c = int(round(price_to_y(cl)))

        canvas.vline(cx, min(y_h, y_l), max(y_h, y_l) + 1, color)
        top_y = min(y_o, y_c)
        bot_y = max(y_o, y_c)
        if bot_y == top_y:
            bot_y = top_y + 1
        canvas.fill_rect(cx - half_w, top_y, cx - half_w + body_w, bot_y + 1, color)

    # Draw Overlay Lines (EMA / SMA)
    if has_overlays and overlays:
        for ov_idx, ov in enumerate(overlays):
            vals = ov.get("values", [])
            color = ov.get("color") or OVERLAY_PALETTE[ov_idx % len(OVERLAY_PALETTE)]
            segment: List[Tuple[float, float]] = []
            for idx in range(min(n, len(vals))):
                v = vals[idx]
                if v is None:
                    if len(segment) >= 2:
                        canvas.draw_polyline(segment, color, main_y0, price_y1 + 2, bold=True)
                    segment = []
                else:
                    segment.append((idx_to_cx(idx), price_to_y(float(v))))
            if len(segment) >= 2:
                canvas.draw_polyline(segment, color, main_y0, price_y1 + 2, bold=True)

    # Draw Horizontal Price Levels (Support / Resistance / Entry / SL / TP)
    if levels:
        for lv in levels:
            lp = lv.get("price")
            if lp is None:
                continue
            price_val = float(lp)
            label_txt = str(lv.get("label") or "").strip()
            lv_color = resolve_level_color(lv.get("color"), label_txt)
            style = str(lv.get("style") or "dashed").strip().lower()
            yl = int(round(price_to_y(price_val)))
            if main_y0 <= yl <= price_y1:
                if style == "solid":
                    canvas.hline(plot_x0, plot_x1, yl, lv_color)
                else:
                    canvas.hline(plot_x0, plot_x1, yl, lv_color, dash=6, gap=4)
                # Price badge on right axis
                badge_y = max(main_y0 + 10, min(price_y1 - 10, yl))
                lv_price_str = f"{price_val:.{prec}f}"
                canvas.fill_rect(plot_x1 + 1, badge_y - 10, width - 2, badge_y + 10, lv_color)
                badge_fg = (15, 19, 26) if (lv_color[0] * 0.299 + lv_color[1] * 0.587 + lv_color[2] * 0.114) > 165 else BADGE_TEXT
                canvas.draw_text(plot_x1 + 8, badge_y - 6, lv_price_str, badge_fg, scale=2)
                # Inline label tag inside plot near right edge
                if label_txt:
                    tw = text_width(label_txt, scale=2)
                    tx = max(plot_x0 + 8, plot_x1 - tw - 12)
                    ty = yl - 20 if yl - 22 >= main_y0 else yl + 6
                    canvas.blend_rect(tx - 5, ty - 3, tx + tw + 5, ty + 17, BG_COLOR, 0.85)
                    canvas.draw_text(tx, ty, label_txt, lv_color, scale=2)

    # Draw Diagonal Trendlines
    if trendlines:
        for tl in trendlines:
            x0 = idx_to_cx(float(tl["start_idx"]))
            y0 = price_to_y(float(tl["start_price"]))
            x1 = idx_to_cx(float(tl["end_idx"]))
            y1 = price_to_y(float(tl["end_price"]))
            label_txt = str(tl.get("label") or "").strip()
            tl_color = resolve_level_color(tl.get("color") or "cyan", label_txt)
            style = str(tl.get("style") or "solid").strip().lower()
            extend = str(tl.get("extend") or "none").strip().lower()
            bold = int(tl.get("thickness", 2) or 2) >= 2
            tl_opacity = max(0.05, min(1.0, float(tl.get("opacity", 1.0))))

            dx = x1 - x0
            dy = y1 - y0
            if dx != 0.0:
                slope = dy / dx
                if extend in ("right", "both"):
                    if x1 >= x0:
                        y1 = y0 + slope * (plot_x1 - x0)
                        x1 = float(plot_x1)
                    else:
                        y0 = y1 + slope * (plot_x1 - x1)
                        x0 = float(plot_x1)
                if extend in ("left", "both"):
                    if x0 <= x1:
                        y0 = y1 + slope * (plot_x0 - x1)
                        x0 = float(plot_x0)
                    else:
                        y1 = y0 + slope * (plot_x0 - x0)
                        x1 = float(plot_x0)

            clipped = _clip_segment(x0, y0, x1, y1, float(plot_x0), float(main_y0), float(plot_x1), float(price_y1))
            if clipped is None:
                continue
            cx0, cy0, cx1, cy1 = clipped

            if style == "dashed":
                canvas.draw_dashed_line_aa(
                    cx0, cy0, cx1, cy1, tl_color,
                    bold=bold,
                    opacity=tl_opacity,
                    clip_x0=plot_x0, clip_x1=plot_x1,
                    clip_y0=main_y0, clip_y1=price_y1 + 1,
                )
            else:
                canvas.draw_line_aa(
                    cx0, cy0, cx1, cy1, tl_color,
                    clip_x0=plot_x0, clip_x1=plot_x1,
                    clip_y0=main_y0, clip_y1=price_y1 + 1,
                    opacity=tl_opacity,
                )
                if bold:
                    canvas.draw_line_aa(
                        cx0, cy0 + 0.85, cx1, cy1 + 0.85, tl_color,
                        clip_x0=plot_x0, clip_x1=plot_x1,
                        clip_y0=main_y0, clip_y1=price_y1 + 1,
                        opacity=tl_opacity,
                    )

            if label_txt:
                tw = text_width(label_txt, scale=1)
                lx = max(plot_x0 + 4, min(plot_x1 - tw - 6, int(round(cx1)) - tw - 4))
                ly = max(main_y0 + 4, min(price_y1 - 11, int(round(cy1)) - 12))
                canvas.blend_rect(lx - 3, ly - 2, lx + tw + 3, ly + 9, BG_COLOR, 0.82)
                canvas.draw_text(lx, ly, label_txt, tl_color, scale=1)

    # Last-price dashed line + right-axis colored badge
    last_color = UP_COLOR if last_close >= last_open else DOWN_COLOR
    y_last = max(main_y0 + 10, min(price_y1 - 10, int(round(price_to_y(last_close)))))
    canvas.hline(plot_x0, plot_x1, y_last, last_color, dash=4, gap=4)
    badge_text = f"{last_close:.{prec}f}"
    canvas.fill_rect(plot_x1 + 1, y_last - 11, width - 2, y_last + 11, last_color)
    canvas.draw_text(plot_x1 + 8, y_last - 6, badge_text, BADGE_TEXT, scale=2)

    # Sub-Panes (RSI & MACD)
    cur_y = main_y1
    if has_rsi and rsi_series:
        pane_y0 = cur_y
        pane_y1 = cur_y + sub_pane_h
        cur_y = pane_y1
        canvas.hline(0, width, pane_y0, BORDER_COLOR)

        inner_y0 = pane_y0 + 22
        inner_y1 = pane_y1 - 8
        inner_h = max(20, inner_y1 - inner_y0)

        def rsi_to_y(val: float) -> float:
            clamped = max(0.0, min(100.0, val))
            return inner_y0 + ((100.0 - clamped) / 100.0) * inner_h

        y70 = int(round(rsi_to_y(70.0)))
        y50 = int(round(rsi_to_y(50.0)))
        y30 = int(round(rsi_to_y(30.0)))

        # TradingView RSI translucent purple band (30..70)
        canvas.blend_rect(plot_x0, y70, plot_x1, y30, RSI_BAND_COLOR, 0.09)
        canvas.hline(plot_x0, plot_x1, y70, (70, 78, 98), dash=3, gap=4)
        canvas.hline(plot_x0, plot_x1, y50, GRID_COLOR, dash=2, gap=6)
        canvas.hline(plot_x0, plot_x1, y30, (70, 78, 98), dash=3, gap=4)
        canvas.draw_text(plot_x1 + 8, y70 - 6, "70.00", TEXT_AXIS, scale=2)
        canvas.draw_text(plot_x1 + 8, y30 - 6, "30.00", TEXT_AXIS, scale=2)

        vals = rsi_series["values"]
        seg: List[Tuple[float, float]] = []
        for idx in range(min(n, len(vals))):
            v = vals[idx]
            if v is None:
                if len(seg) >= 2:
                    canvas.draw_polyline(seg, RSI_COLOR, pane_y0 + 2, pane_y1 - 2, bold=True)
                seg = []
            else:
                seg.append((idx_to_cx(idx), rsi_to_y(float(v))))
        if len(seg) >= 2:
            canvas.draw_polyline(seg, RSI_COLOR, pane_y0 + 2, pane_y1 - 2, bold=True)

        last_rsi = _last_non_none(vals)
        rsi_lbl = rsi_series.get("label", "RSI 14")
        rx = canvas.draw_text(14, pane_y0 + 6, f"{rsi_lbl} ", TEXT_MUTED, scale=2)
        if last_rsi is not None:
            canvas.draw_text(rx, pane_y0 + 6, f"{last_rsi:.2f}", RSI_COLOR, scale=2)
            y_r = max(pane_y0 + 11, min(pane_y1 - 11, int(round(rsi_to_y(last_rsi)))))
            canvas.fill_rect(plot_x1 + 1, y_r - 9, width - 2, y_r + 9, (126, 87, 194))
            canvas.draw_text(plot_x1 + 8, y_r - 6, f"{last_rsi:.2f}", BADGE_TEXT, scale=2)

    if has_macd and macd_series:
        pane_y0 = cur_y
        pane_y1 = cur_y + sub_pane_h
        cur_y = pane_y1
        canvas.hline(0, width, pane_y0, BORDER_COLOR)

        inner_y0 = pane_y0 + 24
        inner_y1 = pane_y1 - 8
        inner_h = max(20, inner_y1 - inner_y0)

        m_vals = macd_series.get("macd", [])
        s_vals = macd_series.get("signal", [])
        h_vals = macd_series.get("histogram", [])
        all_m = [float(v) for seq in (m_vals, s_vals, h_vals) for v in seq if v is not None]
        m_abs = max((abs(v) for v in all_m), default=1.0)
        if m_abs <= 0.0:
            m_abs = 1.0
        m_max = m_abs * 1.15
        m_min = -m_abs * 1.15

        def macd_to_y(val: float) -> float:
            ratio = (m_max - val) / (m_max - m_min)
            return inner_y0 + ratio * inner_h

        y_zero = int(round(macd_to_y(0.0)))
        canvas.hline(plot_x0, plot_x1, y_zero, (64, 72, 92), dash=3, gap=4)
        canvas.draw_text(plot_x1 + 8, y_zero - 6, "0.00", TEXT_AXIS, scale=2)

        # Histogram bars
        half_w = body_w // 2
        for idx in range(min(n, len(h_vals))):
            hv = h_vals[idx]
            if hv is None:
                continue
            fv = float(hv)
            yh = int(round(macd_to_y(fv)))
            cx = int(round(idx_to_cx(idx)))
            col = UP_COLOR if fv >= 0 else DOWN_COLOR
            top_b = min(y_zero, yh)
            bot_b = max(y_zero, yh)
            if bot_b == top_b:
                bot_b = top_b + 1
            canvas.blend_rect(cx - half_w, top_b, cx - half_w + body_w, bot_b, col, 0.58)

        # MACD & Signal polylines
        for seq, col in ((m_vals, MACD_LINE_COLOR), (s_vals, MACD_SIG_COLOR)):
            seg = []
            for idx in range(min(n, len(seq))):
                v = seq[idx]
                if v is None:
                    if len(seg) >= 2:
                        canvas.draw_polyline(seg, col, pane_y0 + 2, pane_y1 - 2, bold=True)
                    seg = []
                else:
                    seg.append((idx_to_cx(idx), macd_to_y(float(v))))
            if len(seg) >= 2:
                canvas.draw_polyline(seg, col, pane_y0 + 2, pane_y1 - 2, bold=True)

        m_prec = min(prec + 1, 6)
        last_m = _last_non_none(m_vals)
        last_s = _last_non_none(s_vals)
        last_h = _last_non_none(h_vals)
        macd_lbl = macd_series.get("label", "MACD 12,26,9")
        mx = canvas.draw_text(14, pane_y0 + 6, f"{macd_lbl} ", TEXT_MUTED, scale=2)
        if last_m is not None:
            mx = canvas.draw_text(mx, pane_y0 + 6, f"{last_m:.{m_prec}f} ", MACD_LINE_COLOR, scale=2)
        if last_s is not None:
            mx = canvas.draw_text(mx, pane_y0 + 6, f"{last_s:.{m_prec}f} ", MACD_SIG_COLOR, scale=2)
        if last_h is not None:
            h_col = UP_COLOR if last_h >= 0 else DOWN_COLOR
            canvas.draw_text(mx, pane_y0 + 6, f"{last_h:+.{m_prec}f}", h_col, scale=2)

    # Axis separator borders
    canvas.vline(plot_x1, 0, total_height, BORDER_COLOR)
    canvas.hline(0, width, usable_h, BORDER_COLOR)

    # Top-left minimal TradingView header (Row 1: OHLC)
    chg_pct = ((last_close - last_open) / last_open * 100.0) if last_open > 0 else 0.0
    chg_str = f"{chg_pct:+.2f}%"
    hx = 14
    hy = 12
    hx = canvas.draw_text(hx, hy, f"{symbol}  {interval}  {market.upper()}", TEXT_PRIMARY, scale=2)
    hx += 16
    hx = canvas.draw_text(hx, hy, "O ", TEXT_MUTED, scale=2)
    hx = canvas.draw_text(hx, hy, f"{last_open:.{prec}f} ", last_color, scale=2)
    hx = canvas.draw_text(hx, hy, "H ", TEXT_MUTED, scale=2)
    hx = canvas.draw_text(hx, hy, f"{float(last_candle['high']):.{prec}f} ", last_color, scale=2)
    hx = canvas.draw_text(hx, hy, "L ", TEXT_MUTED, scale=2)
    hx = canvas.draw_text(hx, hy, f"{float(last_candle['low']):.{prec}f} ", last_color, scale=2)
    hx = canvas.draw_text(hx, hy, "C ", TEXT_MUTED, scale=2)
    hx = canvas.draw_text(hx, hy, f"{last_close:.{prec}f} ", last_color, scale=2)
    canvas.draw_text(hx, hy, f"({chg_str})", last_color, scale=2)

    # Row 2: Active Overlays Legend
    if has_overlays and overlays:
        ox = 14
        oy = 36
        for ov_idx, ov in enumerate(overlays):
            color = ov.get("color") or OVERLAY_PALETTE[ov_idx % len(OVERLAY_PALETTE)]
            lbl = ov.get("label", f"IND {ov_idx + 1}")
            lv = _last_non_none(ov.get("values", []))
            val_str = f"{lv:.{prec}f}" if lv is not None else "-"
            ox = canvas.draw_text(ox, oy, f"{lbl} ", TEXT_MUTED, scale=2)
            ox = canvas.draw_text(ox, oy, f"{val_str}  ", color, scale=2)

    return canvas


def render_candlestick_png(
    candles: Sequence[Dict[str, Any]],
    *,
    symbol: str,
    interval: str,
    market: str = "futures",
    width: int = 1280,
    height: int = 720,
    overlays: Optional[Sequence[Dict[str, Any]]] = None,
    rsi_series: Optional[Dict[str, Any]] = None,
    macd_series: Optional[Dict[str, Any]] = None,
    show_volume: bool = False,
    levels: Optional[Sequence[Dict[str, Any]]] = None,
    positions: Optional[Sequence[Dict[str, Any]]] = None,
    trendlines: Optional[Sequence[Dict[str, Any]]] = None,
    fibs: Optional[Sequence[Dict[str, Any]]] = None,
    boxes: Optional[Sequence[Dict[str, Any]]] = None,
    right_offset: Optional[int] = None,
) -> bytes:
    """Render a TradingView-style dark-mode candlestick PNG with optional overlays, RSI/MACD panes, volume, and drawings.

    ``height`` is the main candlestick chart height; each active sub-pane (RSI / MACD) adds
    ``SUB_PANE_HEIGHT`` pixels to the total output height so the main chart never gets squished.
    """
    return _render_candlestick_canvas(
        candles,
        symbol=symbol,
        interval=interval,
        market=market,
        width=width,
        height=height,
        overlays=overlays,
        rsi_series=rsi_series,
        macd_series=macd_series,
        show_volume=show_volume,
        levels=levels,
        positions=positions,
        trendlines=trendlines,
        fibs=fibs,
        boxes=boxes,
        right_offset=right_offset,
    ).to_png_bytes()


def render_grid_png(
    rows: Sequence[Sequence[Dict[str, Any]]],
    *,
    divider_width: int = 4,
) -> bytes:
    """Render a grid of candlestick charts (rows of panels) into a single PNG image."""
    if not rows:
        raise ValueError("Cannot render empty chart grid.")
    div = max(0, int(divider_width))
    rendered_rows: List[List[_Canvas]] = [
        [_render_candlestick_canvas(**panel) for panel in row]
        for row in rows
        if row
    ]
    if not rendered_rows:
        raise ValueError("Cannot render empty chart grid.")

    row_widths: List[int] = [
        sum(c.width for c in row) + div * max(0, len(row) - 1)
        for row in rendered_rows
    ]
    row_heights: List[int] = [max(c.height for c in row) for row in rendered_rows]
    total_w = max(row_widths)
    total_h = sum(row_heights) + div * max(0, len(rendered_rows) - 1)
    combined = _Canvas(total_w, total_h, BG_COLOR)
    dst_stride = total_w * 3

    cur_y = 0
    for r_idx, row in enumerate(rendered_rows):
        row_h = row_heights[r_idx]
        cur_x = 0
        for c_idx, canvas in enumerate(row):
            cw_bytes = canvas.width * 3
            x_off = cur_x * 3
            for y in range(canvas.height):
                src = y * cw_bytes
                dst = (cur_y + y) * dst_stride + x_off
                combined.buf[dst : dst + cw_bytes] = canvas.buf[src : src + cw_bytes]
            cur_x += canvas.width
            if c_idx < len(row) - 1 and div > 0:
                combined.fill_rect(cur_x, cur_y, cur_x + div, cur_y + row_h, BORDER_COLOR)
                cur_x += div
        cur_y += row_h
        if r_idx < len(rendered_rows) - 1 and div > 0:
            combined.fill_rect(0, cur_y, total_w, cur_y + div, BORDER_COLOR)
            cur_y += div

    return combined.to_png_bytes()


def render_side_by_side_png(
    left: Dict[str, Any],
    right: Dict[str, Any],
    *,
    divider_width: int = 4,
) -> bytes:
    """Render two candlestick charts side by side (e.g. COIN/USDT | COIN/BTC) into one PNG."""
    return render_grid_png([[left, right]], divider_width=divider_width)
