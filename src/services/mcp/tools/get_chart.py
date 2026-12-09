"""MCP tool: ohlcv_chart — render a TradingView-style candlestick PNG image for visual analysis."""

from __future__ import annotations

import base64
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.cache import read_cached_ohlcv, read_cached_ratio_ohlcv, sync_ratio_to_cache
from core.config import DEFAULT_CACHE_DIR, VALID_INTERVALS, normalize_interval, normalize_symbol, parse_time_to_ms
from services.chart import SUB_PANE_HEIGHT, render_candlestick_png, render_grid_png, render_side_by_side_png
from services.indicators import compute_custom_indicators, parse_indicator_spec
from ._common import load_state, resolve_market

DEFAULT_LIMIT = 100
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
DEFAULT_MTF_WIDTH = 960
DEFAULT_MTF_HEIGHT = 540
SIDE_BY_SIDE_DIVIDER = 4
MAX_MTF_INTERVALS = 4

TOOL_SPEC: Dict[str, Any] = {
    "name": "ohlcv_chart",
    "description": (
        "Render a clean dark-mode TradingView-style candlestick chart PNG from local cached OHLCV candles "
        "and return it as a native MCP image for visual technical analysis. Defaults to pure price action "
        "on the USDT pair (usdtpair=true, btcpair=false). Set usdtpair=false & btcpair=true for COIN/BTC only, "
        "or usdtpair=true & btcpair=true for both side by side in one wide image."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {
                "type": "string",
                "description": "Trading pair or base asset (e.g. BTCUSDT, ETH, SOL).",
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
            "market": {
                "type": "string",
                "enum": ["futures", "spot"],
                "description": "Binance market type. Defaults to saved state market.",
            },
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
                    "Unified list of drawing overlays. Each item has a 'type' (and optional 'interval' and 'pair': 'usdt'|'btc' to target a specific panel): "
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
        "required": ["symbol"],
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
) -> Optional[List[Dict[str, Any]]]:
    """Filter unified drawings list to items targeting a specific (interval, pair) panel."""
    if raw is None or raw == []:
        return None
    if not isinstance(raw, list):
        raise ValueError("'drawings' must be a list of drawing objects.")
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            out.append(item)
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


def _last_val(seq: Any) -> Any:
    if not isinstance(seq, list):
        return seq
    for item in reversed(seq):
        if item is not None:
            return item
    return None


def _prepare_chart_panel(
    all_candles: Sequence[Dict[str, Any]],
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
) -> Tuple[Dict[str, Any], Dict[str, Any], int]:
    """Build renderer kwargs and summary metadata for a single chart panel."""
    plot_candles = list(all_candles[-limit:])
    plot_n = len(plot_candles)

    overlays: List[Dict[str, Any]] = []
    rsi_payload: Optional[Dict[str, Any]] = None
    macd_payload: Optional[Dict[str, Any]] = None
    latest_indicators: Dict[str, Any] = {}

    if parsed_spec:
        comp_spec = {
            "ema": parsed_spec["ema"],
            "sma": parsed_spec["sma"],
            "rsi": parsed_spec["rsi"],
            "atr": parsed_spec["atr"],
            "atr_pct": parsed_spec["atr_pct"],
            "macd": parsed_spec["macd"],
        }
        computed = compute_custom_indicators(all_candles, spec=comp_spec, history=max(2, plot_n))

        def _align(seq: Any) -> List[Optional[float]]:
            if not isinstance(seq, list):
                return [seq] * plot_n
            return list(seq[-plot_n:])

        for p in parsed_spec["ema"]:
            key = f"ema{p}"
            vals = _align(computed.get(key, []))
            overlays.append({"label": f"EMA {p}", "values": vals})
            latest_indicators[key] = _last_val(vals)

        for p in parsed_spec["sma"]:
            key = f"sma{p}"
            vals = _align(computed.get(key, []))
            overlays.append({"label": f"SMA {p}", "values": vals})
            latest_indicators[key] = _last_val(vals)

        if parsed_spec["rsi"]:
            rp = parsed_spec["rsi"][0]
            key = f"rsi{rp}"
            vals = _align(computed.get(key, []))
            rsi_payload = {"label": f"RSI {rp}", "values": vals}
            latest_indicators[key] = _last_val(vals)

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
                    "macd": _last_val(m_line),
                    "signal": _last_val(s_line),
                    "histogram": _last_val(h_line),
                }

    dr = drawings or {}
    render_kwargs: Dict[str, Any] = {
        "candles": plot_candles,
        "symbol": display_symbol,
        "interval": interval,
        "market": market,
        "width": width,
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
        "latest_close": float(last["close"]),
        "period_high": max(float(c["high"]) for c in plot_candles),
        "period_low": min(float(c["low"]) for c in plot_candles),
        "latest_time_utc": last.get("datetime_utc") or last.get("open_time_utc"),
    }
    if latest_indicators:
        panel_meta["indicators"] = latest_indicators
    return render_kwargs, panel_meta, actual_height


def _load_candles_for_pair(
    *,
    norm_sym: str,
    interval: str,
    market: str,
    cache_dir: str,
    read_limit: int,
    btcpair_only: bool,
) -> Tuple[List[Dict[str, Any]], str]:
    if not btcpair_only:
        cached = read_cached_ohlcv(
            symbol=norm_sym,
            interval=interval,
            market=market,
            cache_dir=cache_dir,
            limit=read_limit,
        )
        if not cached or not cached.get("candles"):
            raise ValueError(f"No cached candles for {norm_sym} {interval} ({market}).")
        return cached["candles"], norm_sym

    if norm_sym == "BTCUSDT":
        raise ValueError("btcpair chart is not applicable for BTCUSDT itself.")
    btc_display = f"{norm_sym[:-4] if norm_sym.endswith('USDT') else norm_sym}/BTC"
    btc_cached = read_cached_ratio_ohlcv(
        numerator=norm_sym,
        denominator="BTCUSDT",
        interval=interval,
        market=market,
        cache_dir=cache_dir,
        limit=read_limit,
    )
    if btc_cached is None:
        sync_ratio_to_cache(
            numerator=norm_sym,
            denominator="BTCUSDT",
            interval=interval,
            market=market,
            cache_dir=cache_dir,
        )
        btc_cached = read_cached_ratio_ohlcv(
            numerator=norm_sym,
            denominator="BTCUSDT",
            interval=interval,
            market=market,
            cache_dir=cache_dir,
            limit=read_limit,
        )
    if not btc_cached or not btc_cached.get("candles"):
        raise ValueError(f"No cached ratio candles for {btc_display} {interval} ({market}).")
    return btc_cached["candles"], btc_display


def run(
    args: Dict[str, Any],
    *,
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Render a candlestick PNG chart (single, side-by-side USDT|BTC, or multi-timeframe grid)."""
    del timeout, proxy
    raw_symbol = str(args.get("symbol") or "").strip()
    if not raw_symbol:
        raise ValueError("'symbol' is required.")

    state = load_state(cache_dir)
    market = resolve_market(args, state)
    norm_sym = normalize_symbol(raw_symbol)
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

    # Multi-timeframe grid mode (2-4 intervals)
    if is_mtf:
        grid_rows: List[List[Dict[str, Any]]] = []
        tf_meta: Dict[str, Any] = {}
        row_heights: List[int] = []

        if usdtpair and btcpair:
            for iv in mtf_intervals:
                iv_spec = specs_by_iv.get(iv)
                iv_read_limit = _warmup_limit(iv_spec, limit)
                u_candles, u_sym = _load_candles_for_pair(
                    norm_sym=norm_sym, interval=iv, market=market,
                    cache_dir=cache_dir, read_limit=iv_read_limit, btcpair_only=False,
                )
                b_candles, b_sym = _load_candles_for_pair(
                    norm_sym=norm_sym, interval=iv, market=market,
                    cache_dir=cache_dir, read_limit=iv_read_limit, btcpair_only=True,
                )
                u_dr = _parse_drawings(
                    _filter_drawings_for_panel(raw_drawings, interval=iv, pair="usdt", both_pairs=True),
                    u_candles[-limit:],
                )
                b_dr = _parse_drawings(
                    _filter_drawings_for_panel(raw_drawings, interval=iv, pair="btc", both_pairs=True),
                    b_candles[-limit:],
                )
                u_kw, u_m, u_h = _prepare_chart_panel(
                    u_candles, display_symbol=u_sym, interval=iv, market=market,
                    limit=limit, width=width, height=height,
                    parsed_spec=iv_spec, show_volume=show_volume,
                    drawings=u_dr, right_offset=right_offset,
                )
                b_kw, b_m, b_h = _prepare_chart_panel(
                    b_candles, display_symbol=b_sym, interval=iv, market=market,
                    limit=limit, width=width, height=height,
                    parsed_spec=iv_spec, show_volume=show_volume,
                    drawings=b_dr, right_offset=right_offset,
                )
                grid_rows.append([u_kw, b_kw])
                row_heights.append(max(u_h, b_h))
                tf_meta[iv] = {"coin_usdt": u_m, "coin_btc": b_m}
            total_width = width * 2 + SIDE_BY_SIDE_DIVIDER
        else:
            panels: List[Tuple[str, Dict[str, Any], Dict[str, Any], int]] = []
            active_pair = "usdt" if usdtpair else "btc"
            for idx_iv, iv in enumerate(mtf_intervals):
                iv_spec = specs_by_iv.get(iv)
                iv_read_limit = _warmup_limit(iv_spec, limit)
                candles, disp_sym = _load_candles_for_pair(
                    norm_sym=norm_sym, interval=iv, market=market,
                    cache_dir=cache_dir, read_limit=iv_read_limit, btcpair_only=not usdtpair,
                )
                # For 3 timeframes, span the 3rd panel full width on the bottom row
                p_w = (width * 2 + SIDE_BY_SIDE_DIVIDER) if (len(mtf_intervals) == 3 and idx_iv == 2) else width
                p_dr = _parse_drawings(
                    _filter_drawings_for_panel(raw_drawings, interval=iv, pair=active_pair, both_pairs=False),
                    candles[-limit:],
                )
                p_kw, p_m, p_h = _prepare_chart_panel(
                    candles, display_symbol=disp_sym, interval=iv, market=market,
                    limit=limit, width=p_w, height=height,
                    parsed_spec=iv_spec, show_volume=show_volume,
                    drawings=p_dr, right_offset=right_offset,
                )
                panels.append((iv, p_kw, p_m, p_h))
                tf_meta[iv] = p_m

            if len(panels) == 2:
                grid_rows = [[panels[0][1], panels[1][1]]]
                row_heights = [max(panels[0][3], panels[1][3])]
            elif len(panels) == 3:
                grid_rows = [[panels[0][1], panels[1][1]], [panels[2][1]]]
                row_heights = [max(panels[0][3], panels[1][3]), panels[2][3]]
            else:
                grid_rows = [[panels[0][1], panels[1][1]], [panels[2][1], panels[3][1]]]
                row_heights = [max(panels[0][3], panels[1][3]), max(panels[2][3], panels[3][3])]
            total_width = width * 2 + SIDE_BY_SIDE_DIVIDER

        png_bytes = render_grid_png(grid_rows, divider_width=SIDE_BY_SIDE_DIVIDER)
        b64_data = base64.b64encode(png_bytes).decode("ascii")
        total_height = sum(row_heights) + SIDE_BY_SIDE_DIVIDER * max(0, len(row_heights) - 1)
        metadata: Dict[str, Any] = {
            "symbol": norm_sym,
            "intervals": mtf_intervals,
            "market": market,
            "usdtpair": usdtpair,
            "btcpair": btcpair,
            "layout": "grid",
            "volume": show_volume,
            "width": total_width,
            "height": total_height,
            "mime_type": "image/png",
            "timeframes": tf_meta,
        }
        return {
            **metadata,
            "_mcp_content": [
                {"type": "image", "data": b64_data, "mimeType": "image/png"},
                {"type": "text", "text": json.dumps(metadata, ensure_ascii=False)},
            ],
        }

    # Single-timeframe mode
    parsed_spec = specs_by_iv.get(interval)
    read_limit = _warmup_limit(parsed_spec, limit)
    usdt_candles: Optional[List[Dict[str, Any]]] = None
    btc_candles: Optional[List[Dict[str, Any]]] = None
    btc_display = f"{norm_sym[:-4] if norm_sym.endswith('USDT') else norm_sym}/BTC"
    if usdtpair:
        usdt_candles, _ = _load_candles_for_pair(
            norm_sym=norm_sym, interval=interval, market=market,
            cache_dir=cache_dir, read_limit=read_limit, btcpair_only=False,
        )
    if btcpair:
        btc_candles, btc_display = _load_candles_for_pair(
            norm_sym=norm_sym, interval=interval, market=market,
            cache_dir=cache_dir, read_limit=read_limit, btcpair_only=True,
        )

    # Single-panel mode (USDT only OR BTC only)
    if usdtpair != btcpair:
        target_candles = usdt_candles if usdtpair else btc_candles
        assert target_candles is not None
        display_sym = norm_sym if usdtpair else btc_display
        active_pair = "usdt" if usdtpair else "btc"
        parsed_drawings = _parse_drawings(
            _filter_drawings_for_panel(raw_drawings, interval=interval, pair=active_pair, both_pairs=False),
            target_candles[-limit:],
        )
        render_kwargs, panel_meta, actual_height = _prepare_chart_panel(
            target_candles,
            display_symbol=display_sym,
            interval=interval,
            market=market,
            limit=limit,
            width=width,
            height=height,
            parsed_spec=parsed_spec,
            show_volume=show_volume,
            drawings=parsed_drawings,
            right_offset=right_offset,
        )
        png_bytes = render_candlestick_png(**render_kwargs)
        b64_data = base64.b64encode(png_bytes).decode("ascii")
        metadata = {
            **panel_meta,
            "interval": interval,
            "market": market,
            "usdtpair": usdtpair,
            "btcpair": btcpair,
            "volume": show_volume,
            "width": width,
            "height": actual_height,
            "mime_type": "image/png",
        }
        return {
            **metadata,
            "_mcp_content": [
                {"type": "image", "data": b64_data, "mimeType": "image/png"},
                {"type": "text", "text": json.dumps(metadata, ensure_ascii=False)},
            ],
        }

    # Side-by-side mode: COIN/USDT (left) | COIN/BTC (right)
    assert usdt_candles is not None and btc_candles is not None
    left_drawings = _parse_drawings(
        _filter_drawings_for_panel(raw_drawings, interval=interval, pair="usdt", both_pairs=True),
        usdt_candles[-limit:],
    )
    right_drawings = _parse_drawings(
        _filter_drawings_for_panel(raw_drawings, interval=interval, pair="btc", both_pairs=True),
        btc_candles[-limit:],
    )
    left_kwargs, left_meta, left_h = _prepare_chart_panel(
        usdt_candles,
        display_symbol=norm_sym,
        interval=interval,
        market=market,
        limit=limit,
        width=width,
        height=height,
        parsed_spec=parsed_spec,
        show_volume=show_volume,
        drawings=left_drawings,
        right_offset=right_offset,
    )
    right_kwargs, right_meta, right_h = _prepare_chart_panel(
        btc_candles,
        display_symbol=btc_display,
        interval=interval,
        market=market,
        limit=limit,
        width=width,
        height=height,
        parsed_spec=parsed_spec,
        show_volume=show_volume,
        drawings=right_drawings,
        right_offset=right_offset,
    )
    png_bytes = render_side_by_side_png(left_kwargs, right_kwargs, divider_width=SIDE_BY_SIDE_DIVIDER)
    b64_data = base64.b64encode(png_bytes).decode("ascii")
    total_width = width * 2 + SIDE_BY_SIDE_DIVIDER
    total_height = max(left_h, right_h)

    metadata = {
        "symbol": norm_sym,
        "interval": interval,
        "market": market,
        "usdtpair": True,
        "btcpair": True,
        "layout": "side_by_side",
        "volume": show_volume,
        "width": total_width,
        "height": total_height,
        "mime_type": "image/png",
        "coin_usdt": left_meta,
        "coin_btc": right_meta,
    }
    return {
        **metadata,
        "_mcp_content": [
            {"type": "image", "data": b64_data, "mimeType": "image/png"},
            {"type": "text", "text": json.dumps(metadata, ensure_ascii=False)},
        ],
    }
