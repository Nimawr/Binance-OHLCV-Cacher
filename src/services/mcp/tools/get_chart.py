"""MCP tool: ohlcv_chart — render a TradingView-style candlestick PNG image for visual analysis."""

from __future__ import annotations

import base64
import json
from bisect import bisect_right
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.config import DEFAULT_CACHE_DIR, VALID_INTERVALS, ms_to_iso, normalize_interval, normalize_symbol, parse_time_to_ms
from core.exchanges import supports_ratio
from services.chart import SUB_PANE_HEIGHT, render_grid_png
from services.indicators import compute_custom_indicators, parse_indicator_spec
from ._common import (
    AS_OF_PROPERTY,
    CLOSED_ONLY_PROPERTY,
    END_TIME_PROPERTY,
    EXCHANGE_PROPERTY,
    MARKET_PROPERTY,
    START_TIME_PROPERTY,
    candle_quality,
    candle_window,
    load_state,
    parse_as_of,
    parse_time_range,
    read_analysis_intervals,
    resolve_closed_only,
    resolve_exchange_market,
)

DEFAULT_LIMIT = 100
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
DEFAULT_MTF_WIDTH = 960
DEFAULT_MTF_HEIGHT = 540
SIDE_BY_SIDE_DIVIDER = 4
MAX_MTF_INTERVALS = 4
MAX_MULTI_SYMBOLS = 4

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_chart",
    "description": (
        "Render a clean dark-mode TradingView-style candlestick chart PNG from local cached OHLCV candles "
        "and return it as a native MCP image for visual technical analysis. Supports a single 'symbol' "
        "(with optional 'intervals' MTF grid and/or usdtpair/btcpair side-by-side) or multiple 'symbols' "
        "(e.g. ['USDT.D', 'TOTAL3', 'BTC.D']) rendered together in one grid image where rows are symbols "
        "and columns are timeframes. Available panels are rendered and missing panels are reported in unavailable_panels."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "closed_only": CLOSED_ONLY_PROPERTY,
            "start_time": START_TIME_PROPERTY,
            "end_time": END_TIME_PROPERTY,
            "as_of": AS_OF_PROPERTY,
            "symbol": {
                "type": "string",
                "description": "Single trading pair, base asset, or macro index (e.g. BTCUSDT, ETH, SOL, USDT.D). Required unless 'symbols' is provided.",
            },
            "symbols": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional list of 2-4 symbols to render together in a single multi-symbol grid image "
                    "(e.g. ['USDT.D', 'TOTAL3', 'BTC.D']). Rows correspond to symbols and columns to 'intervals' "
                    "(or a 2-column grid when using a single 'interval'). Overrides 'symbol'."
                ),
            },
            "interval": {
                "type": "string",
                "description": "Single candlestick timeframe (e.g. 15m, 1h, 4h, 1d). Defaults to first saved interval or '1h'.",
            },
            "intervals": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional list of 2-4 timeframes to render together in a single multi-timeframe grid image "
                    "(e.g. ['4h', '1h', '15m'] or ['4h', '1h', '15m', '5m']). Overrides 'interval'."
                ),
            },
            "exchange": EXCHANGE_PROPERTY,
            "market": MARKET_PROPERTY,
            "limit": {
                "type": "integer",
                "description": "Number of recent candles to plot (10-300). Default 100.",
                "default": DEFAULT_LIMIT,
                "minimum": 10,
                "maximum": 300,
            },
            "usdtpair": {
                "type": "boolean",
                "description": "Include the coin/USDT chart panel. Default true.",
                "default": True,
            },
            "btcpair": {
                "type": "boolean",
                "description": (
                    "Include the coin/BTC ratio chart panel. Default false. "
                    "When both usdtpair and btcpair are true, renders them side by side in a single wide PNG."
                ),
                "default": False,
            },
            "indicators": {
                "description": (
                    "Optional indicators to plot. List of names (e.g. ['ema20', 'ema50', 'rsi14', 'macd']), "
                    "config object ({'ema': [9, 21], 'sma': [200]}), or per-timeframe map in MTF mode "
                    "({'4h': ['ema50', 'ema200'], '15m': ['ema9', 'rsi14']})."
                ),
            },
            "volume": {
                "type": "boolean",
                "description": "If true, draw translucent volume bars at the bottom of the price pane.",
                "default": False,
            },
            "drawings": {
                "type": "array",
                "description": (
                    "Unified list of drawing overlays. Each item has a 'type' (and optional 'symbol', 'interval', and 'pair': 'usdt'|'btc' to target a specific panel): "
                    "'level' ({type:'level', price, label?, color?, style?:'dashed'|'solid'}), "
                    "'trendline' ({type:'trendline', start, start_price, end, end_price, color?, opacity?, style?, extend?, thickness?, label?}), "
                    "'box' ({type:'box', start, end?, extend_right?, top, bottom, color?, opacity?, border?:'solid'|'dashed'|'none', border_opacity?, label?}), "
                    "'positionbox' ({type:'positionbox', entry, sl, target, side?:'long'|'short', start?, end?|bars?, label?}), "
                    "'fib' ({type:'fib', start, start_price, end, end_price, levels?, extend_right?, opacity?})."
                ),
            },
            "right_offset": {
                "type": "integer",
                "description": "Empty candle slots on the right of the latest candle (0-50). Omit for auto.",
                "minimum": 0,
                "maximum": 50,
            },
            "width": {
                "type": "integer",
                "description": "Chart panel width in pixels (640-1920). Default 1280 (doubled when both pairs enabled).",
                "default": DEFAULT_WIDTH,
                "minimum": 640,
                "maximum": 1920,
            },
            "height": {
                "type": "integer",
                "description": "Main candlestick chart height in pixels (360-1080). Default 720 (sub-panes add height).",
                "default": DEFAULT_HEIGHT,
                "minimum": 360,
                "maximum": 1080,
            },
        },
    },
}


def _resolve_bar_index(raw: Any, candles: Sequence[Dict[str, Any]], default: float) -> float:
    n = len(candles)
    if raw is None:
        return default
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if val >= 1_000_000_000:
            ts_ms = int(val if val > 10**11 else val * 1000)
            best_idx = min(range(n), key=lambda i: abs(int(candles[i]["timestamp"]) - ts_ms))
            return float(best_idx)
        return (n + val) if val < 0 else val
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return default
        try:
            return _resolve_bar_index(float(txt), candles, default)
        except ValueError:
            ts_ms = parse_time_to_ms(txt)
            if ts_ms is not None and n > 0:
                best_idx = min(range(n), key=lambda i: abs(int(candles[i]["timestamp"]) - ts_ms))
                return float(best_idx)
    raise ValueError(f"Invalid candle position '{raw}'. Use a bar index (e.g. -10, 85) or ISO/Unix timestamp.")


def _parse_drawings(
    raw: Any,
    candles: Sequence[Dict[str, Any]],
) -> Dict[str, Optional[List[Dict[str, Any]]]]:
    """Parse unified `drawings` array into renderer buckets: levels, positions, trendlines, fibs, boxes."""
    levels: List[Dict[str, Any]] = []
    positions: List[Dict[str, Any]] = []
    trendlines: List[Dict[str, Any]] = []
    fibs: List[Dict[str, Any]] = []
    boxes: List[Dict[str, Any]] = []

    if raw is None or raw == []:
        return {"levels": None, "positions": None, "trendlines": None, "fibs": None, "boxes": None}
    if not isinstance(raw, list):
        raise ValueError("'drawings' must be a list of drawing objects.")

    n = len(candles)
    default_fib_ratios = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0]

    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each item in 'drawings' must be an object with a 'type' field.")
        dtype = str(item.get("type") or "").strip().lower()
        if not dtype:
            raise ValueError("Each drawing object must specify 'type' (level, trendline, box, positionbox, fib).")

        if dtype in ("level", "hline"):
            if item.get("price") is None:
                raise ValueError("Drawing of type 'level' requires 'price'.")
            levels.append(
                {
                    "price": float(item["price"]),
                    "label": str(item.get("label") or "").strip()[:24],
                    "color": str(item["color"]).strip() if item.get("color") else None,
                    "style": "solid" if str(item.get("style") or "").strip().lower() == "solid" else "dashed",
                }
            )
        elif dtype in ("positionbox", "position", "longbox", "shortbox", "long", "short"):
            if item.get("entry") is None:
                raise ValueError(f"Drawing of type '{dtype}' requires 'entry'.")
            raw_sl = item.get("sl", item.get("stop_loss"))
            raw_tp = item.get("target", item.get("tp"))
            if raw_sl is None or raw_tp is None:
                raise ValueError(f"Drawing of type '{dtype}' requires 'sl' and 'target' (or 'tp').")
            entry = float(item["entry"])
            sl = float(raw_sl)
            target = float(raw_tp)
            raw_side = str(item.get("side") or "").strip().lower()
            if raw_side in ("long", "short"):
                side = raw_side
            elif dtype in ("longbox", "long"):
                side = "long"
            elif dtype in ("shortbox", "short"):
                side = "short"
            else:
                side = "long" if target >= entry else "short"
            start_idx = _resolve_bar_index(item.get("start"), candles, default=float(max(0, n - 1)))
            if item.get("end") is not None:
                end_idx = _resolve_bar_index(item.get("end"), candles, default=start_idx + 12.0)
            else:
                bars = max(1, min(200, int(item.get("bars", 14) or 14)))
                end_idx = start_idx + float(bars)
            positions.append(
                {
                    "type": side,
                    "entry": entry,
                    "sl": sl,
                    "target": target,
                    "start_idx": start_idx,
                    "end_idx": end_idx,
                    "label": str(item.get("label") or "").strip()[:18],
                }
            )
        elif dtype in ("box", "zone", "rect", "ob"):
            raw_top = item.get("top", item.get("high", item.get("price1")))
            raw_bot = item.get("bottom", item.get("low", item.get("price2")))
            if raw_top is None or raw_bot is None:
                raise ValueError("Drawing of type 'box' requires 'top' and 'bottom' (or 'high'/'low').")
            raw_start = item.get("start", item.get("from"))
            if raw_start is None:
                raise ValueError("Drawing of type 'box' requires 'start'.")
            start_idx = _resolve_bar_index(raw_start, candles, default=0.0)
            raw_end = item.get("end", item.get("to"))
            extend_right = bool(item.get("extend_right", raw_end is None))
            end_idx = _resolve_bar_index(raw_end, candles, default=float(max(0, n - 1))) if raw_end is not None else float(max(0, n - 1))
            border = str(item.get("border") or "solid").strip().lower()
            if border not in ("solid", "dashed", "none"):
                border = "solid"
            boxes.append(
                {
                    "start_idx": start_idx,
                    "end_idx": end_idx,
                    "extend_right": extend_right,
                    "top": float(raw_top),
                    "bottom": float(raw_bot),
                    "color": str(item.get("color") or "blue").strip(),
                    "opacity": max(0.0, min(0.65, float(item.get("opacity", 0.14)))),
                    "border": border,
                    "border_opacity": max(0.0, min(1.0, float(item.get("border_opacity", 0.45)))),
                    "label": str(item.get("label") or "").strip()[:24],
                }
            )
        elif dtype in ("trendline", "line", "ray"):
            raw_start = item.get("start", item.get("from"))
            raw_end = item.get("end", item.get("to"))
            raw_sp = item.get("start_price", item.get("from_price"))
            raw_ep = item.get("end_price", item.get("to_price"))
            if raw_start is None or raw_end is None or raw_sp is None or raw_ep is None:
                raise ValueError("Drawing of type 'trendline' requires 'start', 'start_price', 'end', and 'end_price'.")
            extend = str(item.get("extend") or ("right" if dtype == "ray" else "none")).strip().lower()
            if extend not in ("none", "right", "left", "both"):
                extend = "none"
            trendlines.append(
                {
                    "start_idx": _resolve_bar_index(raw_start, candles, default=0.0),
                    "start_price": float(raw_sp),
                    "end_idx": _resolve_bar_index(raw_end, candles, default=float(max(0, n - 1))),
                    "end_price": float(raw_ep),
                    "color": str(item.get("color") or "cyan").strip(),
                    "opacity": max(0.05, min(1.0, float(item.get("opacity", 1.0)))),
                    "style": "dashed" if str(item.get("style") or "").strip().lower() == "dashed" else "solid",
                    "extend": extend,
                    "thickness": max(1, min(3, int(item.get("thickness", item.get("width", 2)) or 2))),
                    "label": str(item.get("label") or "").strip()[:24],
                }
            )
        elif dtype in ("fib", "fib_retracement", "fibonacci"):
            raw_start = item.get("start", item.get("from"))
            raw_end = item.get("end", item.get("to"))
            raw_sp = item.get("start_price", item.get("from_price"))
            raw_ep = item.get("end_price", item.get("to_price"))
            if raw_start is None or raw_end is None or raw_sp is None or raw_ep is None:
                raise ValueError("Drawing of type 'fib' requires 'start', 'start_price', 'end', and 'end_price'.")
            ratios = item.get("levels")
            if ratios is None:
                norm_ratios = list(default_fib_ratios)
            elif isinstance(ratios, list) and ratios:
                norm_ratios = [float(r) for r in ratios]
            else:
                raise ValueError("fib 'levels' must be a non-empty list of numbers.")
            fibs.append(
                {
                    "start_idx": _resolve_bar_index(raw_start, candles, default=0.0),
                    "start_price": float(raw_sp),
                    "end_idx": _resolve_bar_index(raw_end, candles, default=float(max(0, n - 1))),
                    "end_price": float(raw_ep),
                    "levels": norm_ratios,
                    "extend_right": bool(item.get("extend_right", True)),
                    "opacity": max(0.0, min(0.35, float(item.get("opacity", 0.07)))),
                    "line_opacity": max(0.15, min(1.0, float(item.get("line_opacity", 0.55)))),
                }
            )
        else:
            raise ValueError(
                f"Unsupported drawing type '{dtype}'. Allowed: level, trendline, box, positionbox, fib."
            )

    return {
        "levels": levels or None,
        "positions": positions or None,
        "trendlines": trendlines or None,
        "fibs": fibs or None,
        "boxes": boxes or None,
    }


_INDICATOR_CONFIG_KEYS = {"ema", "sma", "rsi", "atr", "atr_pct", "macd"}


def _filter_drawings_for_panel(
    raw: Any,
    *,
    interval: str,
    pair: str,
    both_pairs: bool,
    symbol: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Filter unified drawings list to items targeting a specific (symbol, interval, pair) panel."""
    if raw is None or raw == []:
        return None
    if not isinstance(raw, list):
        raise ValueError("'drawings' must be a list of drawing objects.")
    norm_target_sym = normalize_symbol(symbol) if symbol else None
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            out.append(item)
            continue
        item_sym = item.get("symbol")
        if item_sym is not None and norm_target_sym is not None:
            if isinstance(item_sym, list):
                allowed_syms = {normalize_symbol(str(x).strip()) for x in item_sym if str(x).strip()}
                if norm_target_sym not in allowed_syms:
                    continue
            elif normalize_symbol(str(item_sym).strip()) != norm_target_sym:
                continue
        item_iv = item.get("interval")
        if item_iv is not None:
            if isinstance(item_iv, list):
                allowed = {normalize_interval(str(x).strip()) for x in item_iv if str(x).strip()}
                if interval not in allowed:
                    continue
            elif normalize_interval(str(item_iv).strip()) != interval:
                continue
        item_pair = item.get("pair")
        if item_pair is not None:
            p = str(item_pair).strip().lower()
            if p not in ("usdt", "btc"):
                raise ValueError("Drawing 'pair' must be 'usdt' or 'btc'.")
            if p != pair:
                continue
        elif both_pairs and pair == "btc":
            # In side-by-side mode, untargeted drawings default to the USDT panel to avoid scale mismatch
            continue
        out.append(item)
    return out or None


def _parse_indicators_by_interval(
    raw: Any,
    intervals: Sequence[str],
) -> Dict[str, Optional[Dict[str, Any]]]:
    """Support either a global indicator spec or a per-timeframe map like {'4h': ['ema50'], '15m': ['rsi14']}."""
    if raw is None or raw == [] or raw == {}:
        return {iv: None for iv in intervals}
    if isinstance(raw, dict):
        keys = [str(k).strip() for k in raw.keys()]
        is_tf_map = bool(keys) and all(
            (k not in _INDICATOR_CONFIG_KEYS) and (k in VALID_INTERVALS or k.lower() in VALID_INTERVALS)
            for k in keys
        )
        if is_tf_map:
            norm_map = {normalize_interval(k): _normalize_chart_indicator_spec(v) for k, v in raw.items()}
            return {iv: norm_map.get(iv) for iv in intervals}
    global_spec = _normalize_chart_indicator_spec(raw)
    return {iv: global_spec for iv in intervals}


def _normalize_chart_indicator_spec(raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None or raw == [] or raw == {}:
        return None
    if isinstance(raw, list):
        normalized = ["rsi14" if str(item).strip().lower() == "rsi" else item for item in raw]
        return parse_indicator_spec(normalized)
    return parse_indicator_spec(raw)


def _warmup_limit(parsed_spec: Optional[Dict[str, Any]], plot_limit: int) -> int:
    if not parsed_spec:
        return plot_limit
    max_period = 0
    for key in ("ema", "sma", "rsi", "atr"):
        if parsed_spec.get(key):
            max_period = max(max_period, max(parsed_spec[key]))
    for mcfg in parsed_spec.get("macd", []):
        max_period = max(max_period, mcfg["slow"] + mcfg["signal"])
    return min(1000, max(plot_limit, plot_limit + max_period + 50))


def _prepare_chart_panel(
    data: Dict[str, Any],
    *,
    display_symbol: str,
    interval: str,
    market: str,
    limit: int,
    width: int,
    height: int,
    parsed_spec: Optional[Dict[str, Any]],
    show_volume: bool,
    drawings: Optional[Dict[str, Optional[List[Dict[str, Any]]]]] = None,
    right_offset: Optional[int] = None,
    from_start: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, Any], int]:
    """Build renderer kwargs and summary metadata for a single chart panel."""
    all_candles = data["candles"]
    plot_candles = all_candles[:limit] if from_start else all_candles[-limit:]
    plot_n = len(plot_candles)
    plot_quality = candle_quality(data, plot_candles, interval)
    timestamps = [int(candle["timestamp"]) for candle in plot_candles]
    gap_before = [bisect_right(timestamps, gap["end_time_ms"]) for gap in plot_quality["gaps"]]

    overlays: List[Dict[str, Any]] = []
    rsi_payload: Optional[Dict[str, Any]] = None
    macd_payload: Optional[Dict[str, Any]] = None
    latest_indicators: Dict[str, Any] = {}
    indicator_count = 0

    if parsed_spec:
        comp_spec = {
            "ema": parsed_spec["ema"],
            "sma": parsed_spec["sma"],
            "rsi": parsed_spec["rsi"],
            "atr": parsed_spec["atr"],
            "atr_pct": parsed_spec["atr_pct"],
            "macd": parsed_spec["macd"],
        }
        indicator_count = candle_quality(data, all_candles, interval)["contiguous_tail_count"]
        computed = compute_custom_indicators(
            all_candles[-indicator_count:], spec=comp_spec, history=max(2, plot_n),
        )

        def _align(seq: Any) -> List[Optional[float]]:
            values = seq[-plot_n:] if isinstance(seq, list) else []
            return [None] * (plot_n - len(values)) + values

        for p in parsed_spec["ema"]:
            key = f"ema{p}"
            vals = _align(computed.get(key, []))
            overlays.append({"label": f"EMA {p}", "values": vals})
            latest_indicators[key] = vals[-1]

        for p in parsed_spec["sma"]:
            key = f"sma{p}"
            vals = _align(computed.get(key, []))
            overlays.append({"label": f"SMA {p}", "values": vals})
            latest_indicators[key] = vals[-1]

        if parsed_spec["rsi"]:
            rp = parsed_spec["rsi"][0]
            key = f"rsi{rp}"
            vals = _align(computed.get(key, []))
            rsi_payload = {"label": f"RSI {rp}", "values": vals}
            latest_indicators[key] = vals[-1]

        if parsed_spec["macd"]:
            mcfg = parsed_spec["macd"][0]
            mkey = f"macd_{mcfg['fast']}_{mcfg['slow']}_{mcfg['signal']}" if len(parsed_spec["macd"]) > 1 else "macd"
            mdata = computed.get(mkey)
            if isinstance(mdata, dict):
                m_line = _align(mdata.get("macd", []))
                s_line = _align(mdata.get("signal", []))
                h_line = _align(mdata.get("histogram", []))
                macd_payload = {
                    "label": f"MACD {mcfg['fast']},{mcfg['slow']},{mcfg['signal']}",
                    "macd": m_line,
                    "signal": s_line,
                    "histogram": h_line,
                }
                latest_indicators["macd"] = {
                    "macd": m_line[-1],
                    "signal": s_line[-1],
                    "histogram": h_line[-1],
                }

    dr = drawings or {}
    render_kwargs: Dict[str, Any] = {
        "candles": plot_candles,
        "symbol": display_symbol,
        "interval": interval,
        "market": market,
        "width": width,
        "gap_before": gap_before,
        "height": height,
        "overlays": overlays or None,
        "rsi_series": rsi_payload,
        "macd_series": macd_payload,
        "show_volume": show_volume,
        "levels": dr.get("levels"),
        "positions": dr.get("positions"),
        "trendlines": dr.get("trendlines"),
        "fibs": dr.get("fibs"),
        "boxes": dr.get("boxes"),
        "right_offset": right_offset,
    }
    sub_count = (1 if rsi_payload else 0) + (1 if macd_payload else 0)
    actual_height = height + sub_count * SUB_PANE_HEIGHT

    last = plot_candles[-1]
    panel_meta: Dict[str, Any] = {
        "symbol": display_symbol,
        "candle_count": plot_n,
        "data_quality": plot_quality,
        "latest_close": float(last["close"]),
        "period_high": max(float(c["high"]) for c in plot_candles),
        "period_low": min(float(c["low"]) for c in plot_candles),
        "latest_time_utc": last.get("datetime_utc") or last.get("open_time_utc"),
    }
    if parsed_spec:
        panel_meta["indicator_candle_count"] = indicator_count
    if latest_indicators:
        panel_meta["indicators"] = latest_indicators
    return render_kwargs, panel_meta, actual_height


def _run_multi_symbol(
    raw_symbols: List[str],
    args: Dict[str, Any],
    *,
    state: Dict[str, Any],
    cache_dir: str,
    timeout: int,
    proxy: Optional[str],
    start_arg: Optional[str],
    end_arg: Optional[str],
    as_of_ms: Optional[int],
    range_mode: bool,
    from_start: bool,
) -> Dict[str, Any]:
    """Render 2-4 symbols in one grid PNG (rows=symbols, cols=intervals when MTF)."""
    default_iv = state["intervals"][0] if state.get("intervals") else "1h"

    raw_intervals = args.get("intervals")
    mtf_intervals: List[str] = []
    if raw_intervals is not None:
        if not isinstance(raw_intervals, list) or not raw_intervals:
            raise ValueError("'intervals' must be a non-empty list of timeframes (e.g. ['1h', '15m']).")
        for raw_iv in raw_intervals:
            iv = normalize_interval(str(raw_iv).strip())
            if iv not in mtf_intervals:
                mtf_intervals.append(iv)
        if len(mtf_intervals) > MAX_MTF_INTERVALS:
            raise ValueError(f"'intervals' supports at most {MAX_MTF_INTERVALS} timeframes per grid image.")

    interval = mtf_intervals[0] if len(mtf_intervals) == 1 else normalize_interval(str(args.get("interval") or default_iv).strip())
    is_mtf = len(mtf_intervals) >= 2
    target_ivs = mtf_intervals if is_mtf else [interval]

    usdtpair = bool(args.get("usdtpair", True))
    btcpair = bool(args.get("btcpair", False))
    if not usdtpair and not btcpair:
        raise ValueError("At least one of 'usdtpair' or 'btcpair' must be true.")
    both_pairs = usdtpair and btcpair
    pairs = ["usdt", "btc"] if both_pairs else ["usdt" if usdtpair else "btc"]
    show_volume = bool(args.get("volume", False))
    closed_only = resolve_closed_only(args)

    limit = max(10, min(300, int(args.get("limit", DEFAULT_LIMIT) or DEFAULT_LIMIT)))
    width = max(640, min(1920, int(args.get("width") or DEFAULT_MTF_WIDTH)))
    height = max(360, min(1080, int(args.get("height") or DEFAULT_MTF_HEIGHT)))

    specs_by_iv = _parse_indicators_by_interval(args.get("indicators"), target_ivs)
    raw_offset = args.get("right_offset")
    right_offset = max(0, min(50, int(raw_offset))) if raw_offset is not None else None
    raw_drawings = args.get("drawings", args.get("drawtool"))

    unavailable: List[Dict[str, str]] = []
    # list of (norm_sym, exchange, market, available_by_iv)
    symbol_entries: List[Tuple[str, str, str, Dict[str, List[Tuple[str, Dict[str, Any], str]]]]] = []
    read_limits = {iv: _warmup_limit(specs_by_iv.get(iv), limit) for iv in target_ivs}

    for raw_sym in raw_symbols:
        exchange, market = resolve_exchange_market(args, state, symbol=raw_sym)
        norm_sym = normalize_symbol(raw_sym)
        ratio_supported = supports_ratio(market)
        fetched_by_iv = read_analysis_intervals(
            symbol=norm_sym,
            intervals=target_ivs,
            market=market,
            cache_dir=cache_dir,
            btcpair=btcpair and ratio_supported,
            usdtpair=usdtpair,
            limits={iv: None if (closed_only or range_mode) else read_limits[iv] for iv in target_ivs},
            timeout=None if as_of_ms is not None else timeout,
            proxy=proxy,
            start_time=start_arg,
            end_time=end_arg,
            as_of_ms=as_of_ms,
        )
        available_by_iv: Dict[str, List[Tuple[str, Dict[str, Any], str]]] = {}
        for iv in target_ivs:
            read_limit = read_limits[iv]
            series = fetched_by_iv[iv]
            for pair in pairs:
                if pair == "btc" and not ratio_supported:
                    unavailable.append({
                        "symbol": norm_sym, "interval": iv, "pair": pair, "status": "not_applicable",
                        "reason": f"A BTC ratio chart is not applicable to {exchange} ({market}).",
                    })
                    continue
                if pair == "btc" and norm_sym == "BTCUSDT":
                    unavailable.append({
                        "symbol": norm_sym, "interval": iv, "pair": pair, "status": "not_applicable",
                        "reason": "A BTC ratio chart is not applicable to BTCUSDT.",
                    })
                    continue
                data = series.get(f"coin_{pair}")
                display_symbol = norm_sym if pair == "usdt" else f"{norm_sym.removesuffix('USDT')}/BTC"
                if not data or not data["candles"]:
                    unavailable.append({
                        "symbol": norm_sym, "interval": iv, "pair": pair, "status": "cache_miss",
                        "reason": f"No cached candles for {display_symbol} {iv} ({market}).",
                    })
                    continue
                if closed_only:
                    candles = candle_window(data, read_limit, closed_only=True, from_start=from_start)
                    if not candles:
                        unavailable.append({
                            "symbol": norm_sym, "interval": iv, "pair": pair, "status": "no_closed_candles",
                            "reason": f"No closed cached candles for {display_symbol} {iv} ({market}).",
                        })
                        continue
                    data = {**data, "candles": candles}
                available_by_iv.setdefault(iv, []).append((pair, data, display_symbol))
        if available_by_iv:
            symbol_entries.append((norm_sym, exchange, market, available_by_iv))

    norm_symbols = [normalize_symbol(s) for s in raw_symbols]
    metadata: Dict[str, Any] = {
        "symbols": norm_symbols,
        "layout": "multi_symbol_grid",
        "usdtpair": usdtpair,
        "btcpair": btcpair,
        "volume": show_volume,
        "closed_only": closed_only,
    }
    metadata.update({"intervals": target_ivs} if is_mtf else {"interval": interval})
    if as_of_ms is not None:
        metadata["as_of"] = ms_to_iso(as_of_ms)
    if unavailable:
        metadata["unavailable_panels"] = unavailable
    if not symbol_entries:
        return {**metadata, "status": "unavailable"}

    charts_meta: Dict[str, Any] = {}
    rows: List[List[Dict[str, Any]]] = []
    row_heights: List[int] = []

    single_iv_mode = not is_mtf
    for sym_idx, (norm_sym, exchange, market, available_by_iv) in enumerate(symbol_entries):
        row_panels: List[Dict[str, Any]] = []
        row_h_candidates: List[int] = []
        timeframes_meta: Dict[str, Any] = {}
        for iv, entries in available_by_iv.items():
            panel_metadata: Dict[str, Any] = {}
            for pair, data, display_symbol in entries:
                panel_width = width
                if single_iv_mode and not both_pairs and len(symbol_entries) == 3 and sym_idx == 2:
                    panel_width = min(1920, 2 * width + SIDE_BY_SIDE_DIVIDER)
                panel_limit = len(data["candles"]) if range_mode else limit
                plot_slice = data["candles"][-panel_limit:] if panel_limit > 0 else data["candles"]
                drawings = _parse_drawings(
                    _filter_drawings_for_panel(
                        raw_drawings, interval=iv, pair=pair, both_pairs=both_pairs, symbol=norm_sym,
                    ),
                    plot_slice,
                )
                panel, details, panel_height = _prepare_chart_panel(
                    data, display_symbol=display_symbol, interval=iv, market=market, limit=panel_limit,
                    width=panel_width, height=height, parsed_spec=specs_by_iv.get(iv), show_volume=show_volume,
                    drawings=drawings, right_offset=right_offset, from_start=from_start,
                )
                panel_metadata[f"coin_{pair}"] = details
                row_panels.append(panel)
                row_h_candidates.append(panel_height)
            timeframes_meta[iv] = panel_metadata if both_pairs else next(iter(panel_metadata.values()))

        charts_meta[norm_sym] = {
            "exchange": exchange,
            "market": market,
            **({"timeframes": timeframes_meta} if is_mtf else timeframes_meta[interval]),
        }

        if single_iv_mode and not both_pairs and sym_idx % 2 == 1:
            rows[-1].extend(row_panels)
            row_heights[-1] = max(row_heights[-1], *row_h_candidates)
        else:
            rows.append(row_panels)
            row_heights.append(max(row_h_candidates))

    total_width = max(
        sum(panel["width"] for panel in row) + SIDE_BY_SIDE_DIVIDER * (len(row) - 1)
        for row in rows
    )
    total_height = sum(row_heights) + SIDE_BY_SIDE_DIVIDER * (len(rows) - 1)
    metadata.update({
        "status": "partial" if unavailable else "ok",
        "width": total_width,
        "height": total_height,
        "mime_type": "image/png",
        "charts": charts_meta,
    })
    png_bytes = render_grid_png(rows, divider_width=SIDE_BY_SIDE_DIVIDER)
    return {
        **metadata,
        "_mcp_content": [
            {"type": "image", "data": base64.b64encode(png_bytes).decode("ascii"), "mimeType": "image/png"},
            {"type": "text", "text": json.dumps(metadata, ensure_ascii=False)},
        ],
    }


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Render a candlestick PNG chart (single, side-by-side USDT|BTC, MTF grid, or multi-symbol grid)."""
    start_ms, end_ms = parse_time_range(args)
    as_of_ms = parse_as_of(args)
    range_mode = start_ms is not None or end_ms is not None
    start_arg = str(start_ms) if start_ms is not None else None
    end_arg = str(end_ms) if end_ms is not None else None
    from_start = False

    state = load_state(cache_dir)

    raw_symbols = args.get("symbols")
    if raw_symbols is not None:
        if not isinstance(raw_symbols, list) or not raw_symbols:
            raise ValueError("'symbols' must be a non-empty list of symbols (e.g. ['USDT.D', 'TOTAL3', 'BTC.D']).")
        deduped: List[str] = []
        seen: set[str] = set()
        for item in raw_symbols:
            s = str(item or "").strip()
            if not s:
                continue
            ns = normalize_symbol(s)
            if ns not in seen:
                seen.add(ns)
                deduped.append(s)
        if not deduped:
            raise ValueError("'symbols' must contain at least one valid symbol.")
        if len(deduped) > MAX_MULTI_SYMBOLS:
            raise ValueError(f"'symbols' supports at most {MAX_MULTI_SYMBOLS} symbols per grid image.")
        if len(deduped) >= 2:
            return _run_multi_symbol(
                deduped,
                args,
                state=state,
                cache_dir=cache_dir,
                timeout=timeout,
                proxy=proxy,
                start_arg=start_arg,
                end_arg=end_arg,
                as_of_ms=as_of_ms,
                range_mode=range_mode,
                from_start=from_start,
            )
        raw_symbol = deduped[0]
    else:
        raw_symbol = str(args.get("symbol") or "").strip()

    if not raw_symbol:
        raise ValueError("Either 'symbol' or 'symbols' is required.")

    exchange, market = resolve_exchange_market(args, state, symbol=raw_symbol)
    norm_sym = normalize_symbol(raw_symbol)
    ratio_supported = supports_ratio(market)
    default_iv = state["intervals"][0] if state.get("intervals") else "1h"

    raw_intervals = args.get("intervals")
    mtf_intervals: List[str] = []
    if raw_intervals is not None:
        if not isinstance(raw_intervals, list) or not raw_intervals:
            raise ValueError("'intervals' must be a non-empty list of timeframes (e.g. ['4h', '1h', '15m']).")
        for raw_iv in raw_intervals:
            iv = normalize_interval(str(raw_iv).strip())
            if iv not in mtf_intervals:
                mtf_intervals.append(iv)
        if len(mtf_intervals) > MAX_MTF_INTERVALS:
            raise ValueError(f"'intervals' supports at most {MAX_MTF_INTERVALS} timeframes per grid image.")

    interval = mtf_intervals[0] if len(mtf_intervals) == 1 else normalize_interval(str(args.get("interval") or default_iv).strip())
    is_mtf = len(mtf_intervals) >= 2

    usdtpair = bool(args.get("usdtpair", True))
    btcpair = bool(args.get("btcpair", False))
    if not usdtpair and not btcpair:
        raise ValueError("At least one of 'usdtpair' or 'btcpair' must be true.")
    show_volume = bool(args.get("volume", False))
    closed_only = resolve_closed_only(args)

    limit = max(10, min(300, int(args.get("limit", DEFAULT_LIMIT) or DEFAULT_LIMIT)))
    def_w = DEFAULT_MTF_WIDTH if is_mtf else DEFAULT_WIDTH
    def_h = DEFAULT_MTF_HEIGHT if is_mtf else DEFAULT_HEIGHT
    width = max(640, min(1920, int(args.get("width") or def_w)))
    height = max(360, min(1080, int(args.get("height") or def_h)))

    target_ivs = mtf_intervals if is_mtf else [interval]
    specs_by_iv = _parse_indicators_by_interval(args.get("indicators"), target_ivs)
    raw_offset = args.get("right_offset")
    right_offset = max(0, min(50, int(raw_offset))) if raw_offset is not None else None
    raw_drawings = args.get("drawings", args.get("drawtool"))

    both_pairs = usdtpair and btcpair
    pairs = ["usdt", "btc"] if both_pairs else ["usdt" if usdtpair else "btc"]
    unavailable: List[Dict[str, str]] = []
    available: Dict[str, List[Tuple[str, Dict[str, Any], str]]] = {}
    read_limits = {iv: _warmup_limit(specs_by_iv.get(iv), limit) for iv in target_ivs}
    fetched_by_iv = read_analysis_intervals(
        symbol=norm_sym,
        intervals=target_ivs,
        market=market,
        cache_dir=cache_dir,
        btcpair=btcpair and ratio_supported,
        usdtpair=usdtpair,
        limits={iv: None if (closed_only or range_mode) else read_limits[iv] for iv in target_ivs},
        timeout=None if as_of_ms is not None else timeout,
        proxy=proxy,
        start_time=start_arg,
        end_time=end_arg,
        as_of_ms=as_of_ms,
    )
    for iv in target_ivs:
        read_limit = read_limits[iv]
        series = fetched_by_iv[iv]
        for pair in pairs:
            if pair == "btc" and not ratio_supported:
                unavailable.append({
                    "interval": iv, "pair": pair, "status": "not_applicable",
                    "reason": f"A BTC ratio chart is not applicable to {exchange} ({market}).",
                })
                continue
            if pair == "btc" and norm_sym == "BTCUSDT":
                unavailable.append({
                    "interval": iv, "pair": pair, "status": "not_applicable",
                    "reason": "A BTC ratio chart is not applicable to BTCUSDT.",
                })
                continue
            data = series.get(f"coin_{pair}")
            display_symbol = norm_sym if pair == "usdt" else f"{norm_sym.removesuffix('USDT')}/BTC"
            if not data or not data["candles"]:
                unavailable.append({
                    "interval": iv, "pair": pair, "status": "cache_miss",
                    "reason": f"No cached candles for {display_symbol} {iv} ({market}).",
                })
                continue
            if closed_only:
                candles = candle_window(data, read_limit, closed_only=True, from_start=from_start)
                if not candles:
                    unavailable.append({
                        "interval": iv, "pair": pair, "status": "no_closed_candles",
                        "reason": f"No closed cached candles for {display_symbol} {iv} ({market}).",
                    })
                    continue
                data = {**data, "candles": candles}
            available.setdefault(iv, []).append((pair, data, display_symbol))

    metadata: Dict[str, Any] = {
        "symbol": norm_sym,
        "exchange": exchange,
        "market": market,
        "usdtpair": usdtpair,
        "btcpair": btcpair,
        "volume": show_volume,
        "closed_only": closed_only,
    }
    metadata.update({"intervals": target_ivs} if is_mtf else {"interval": interval})
    if as_of_ms is not None:
        metadata["as_of"] = ms_to_iso(as_of_ms)
    if unavailable:
        metadata["unavailable_panels"] = unavailable
    if not available:
        return {**metadata, "status": "unavailable"}

    timeframes: Dict[str, Any] = {}
    rows: List[List[Dict[str, Any]]] = []
    row_heights: List[int] = []
    for index, (iv, entries) in enumerate(available.items()):
        panels: List[Dict[str, Any]] = []
        heights: List[int] = []
        panel_metadata: Dict[str, Any] = {}
        for pair, data, display_symbol in entries:
            # In a three-panel single-pair grid, the last panel spans both columns.
            panel_width = width
            if not both_pairs and len(available) == 3 and index == 2:
                panel_width = min(1920, 2 * width + SIDE_BY_SIDE_DIVIDER)
            panel_limit = len(data["candles"]) if range_mode else limit
            plot_slice = data["candles"][-panel_limit:] if panel_limit > 0 else data["candles"]
            drawings = _parse_drawings(
                _filter_drawings_for_panel(raw_drawings, interval=iv, pair=pair, both_pairs=both_pairs),
                plot_slice,
            )
            panel, details, panel_height = _prepare_chart_panel(
                data, display_symbol=display_symbol, interval=iv, market=market, limit=panel_limit,
                width=panel_width, height=height, parsed_spec=specs_by_iv.get(iv), show_volume=show_volume,
                drawings=drawings, right_offset=right_offset, from_start=from_start,
            )
            panel_metadata[f"coin_{pair}"] = details
            panels.append(panel)
            heights.append(panel_height)
        timeframes[iv] = panel_metadata if both_pairs else next(iter(panel_metadata.values()))
        if not both_pairs and index % 2 == 1:
            rows[-1].extend(panels)
            row_heights[-1] = max(row_heights[-1], *heights)
        else:
            rows.append(panels)
            row_heights.append(max(heights))

    if is_mtf:
        metadata.update({"layout": "grid", "timeframes": timeframes})
    elif both_pairs:
        layout = "side_by_side" if len(rows[0]) == 2 else "single"
        metadata.update({"layout": layout, **timeframes[interval]})
    else:
        metadata.update(timeframes[interval])

    total_width = max(
        sum(panel["width"] for panel in row) + SIDE_BY_SIDE_DIVIDER * (len(row) - 1)
        for row in rows
    )
    total_height = sum(row_heights) + SIDE_BY_SIDE_DIVIDER * (len(rows) - 1)
    metadata.update({
        "status": "partial" if unavailable else "ok",
        "width": total_width,
        "height": total_height,
        "mime_type": "image/png",
    })
    png_bytes = render_grid_png(rows, divider_width=SIDE_BY_SIDE_DIVIDER)
    return {
        **metadata,
        "_mcp_content": [
            {"type": "image", "data": base64.b64encode(png_bytes).decode("ascii"), "mimeType": "image/png"},
            {"type": "text", "text": json.dumps(metadata, ensure_ascii=False)},
        ],
    }
