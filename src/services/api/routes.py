"""Route handlers and query-parameter parsing for the local REST API."""

from __future__ import annotations

import time
import urllib.parse
from http import HTTPStatus
from typing import Any, Dict, List, Optional, Tuple

from network.rest import _compute_ratio_result
from core.cache.storage import _result_with_candles
from core.config import APP_VERSION, ms_to_iso, normalize_interval, normalize_symbol
from core.exchanges import resolve_exchange_and_market, supports_ratio
from core.formatters import compact_ohlcv_payload
from services.mcp.tools._common import (
    candle_window,
    parse_as_of,
    parse_time_range,
    read_analysis_series,
    read_cached_pair,
)
from services.mcp.tools.get_indicators import run as run_indicators_tool
from services.mcp.tools.get_multi_timeframe_summary import run as run_summary_tool
from services.mcp.tools.get_watchlist import run as run_watchlist_tool
from services.mcp.tools.health import run as run_health_tool
from .context import _LocalApiContext

JsonResponse = Tuple[HTTPStatus, Dict[str, Any]]


def _parse_bool_query_param(qs: Dict[str, List[str]], key: str, default: bool = False) -> bool:
    raw = (qs.get(key, [""])[0] or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"'{key}' query param must be a boolean (0/1 or true/false).")


def _parse_time_query_params(qs: Dict[str, List[str]]) -> Tuple[Optional[int], Optional[int]]:
    raw_start = (qs.get("start_time", [""])[0] or "").strip()
    raw_end = (qs.get("end_time", [""])[0] or "").strip()
    args: Dict[str, Any] = {}
    if raw_start:
        args["start_time"] = raw_start
    if raw_end:
        args["end_time"] = raw_end
    return parse_time_range(args)


def _parse_as_of_query_param(qs: Dict[str, List[str]]) -> Optional[int]:
    raw = (qs.get("as_of", [""])[0] or "").strip()
    if not raw:
        return None
    return parse_as_of({"as_of": raw})


def _apply_ohlcv_window(
    res: Optional[Dict[str, Any]],
    limit: int,
    closed_only: bool,
    from_start: bool = False,
) -> Optional[Dict[str, Any]]:
    if res is None:
        return None
    if not closed_only:
        if limit > 0 and len(res["candles"]) > limit:
            sliced = res["candles"][:limit] if from_start else res["candles"][-limit:]
            return _result_with_candles(res, sliced)
        return res
    eff_limit = limit if limit > 0 else len(res["candles"])
    candles = candle_window(res, eff_limit, closed_only=True, from_start=from_start)
    return _result_with_candles(res, candles)


def _parse_indicator_query_params(qs: Dict[str, Any]) -> Any:
    """Parse either structured indicator query params (ema, sma, rsi, atr, macd) or 'indicators=...'."""
    custom_keys = ("ema", "sma", "rsi", "atr", "macd")
    if any(qs.get(k, [""])[0].strip() for k in custom_keys):
        ind_spec: Dict[str, Any] = {}
        for k in ("ema", "sma", "rsi", "atr"):
            raw_list = (qs.get(k, [""])[0] or "").strip()
            if raw_list:
                ind_spec[k] = [int(x.strip()) for x in raw_list.split(",") if x.strip()]
        raw_macd = (qs.get("macd", [""])[0] or "").strip()
        if raw_macd:
            if raw_macd.lower() in ("1", "true", "yes"):
                ind_spec["macd"] = True
            else:
                mparts = [int(x.strip()) for x in raw_macd.split(",") if x.strip()]
                if len(mparts) != 3:
                    raise ValueError("macd query param must be '1' or 'fast,slow,signal' (e.g. 12,26,9).")
                ind_spec["macd"] = {"fast": mparts[0], "slow": mparts[1], "signal": mparts[2]}
        return ind_spec

    raw_inds = (qs.get("indicators", [""])[0] or "").strip()
    if raw_inds:
        return [s.strip() for s in raw_inds.split(",") if s.strip()]
    return None


def _handle_index() -> JsonResponse:
    return HTTPStatus.OK, {
        "name": "Binance OHLCV Cacher Local REST API",
        "version": APP_VERSION,
        "endpoints": [
            "GET /api/health",
            "GET /api/watchlist",
            "GET /api/ohlcv?symbol=BTCUSDT&interval=1h&market=futures&limit=100&start_time=&end_time=&as_of=&vs=&btcpair=0&closed_only=0&format=full",
            "GET /api/ohlcv/<symbol>/<interval>",
            "GET /api/summary?symbol=BTCUSDT&intervals=15m,1h,4h&start_time=&end_time=&as_of=&btcpair=0&closed_only=0&market=futures",
            "GET /api/indicators?symbol=BTCUSDT&interval=1h&start_time=&end_time=&as_of=&ema=9,21&sma=50,200&macd=12,26,9&closed_only=0&history=1",
            "GET /sse?symbols=BTCUSDT,SOLUSDT&intervals=1m,15m&market=futures",
            "POST /mcp",
        ],
    }


def _handle_health(ctx: _LocalApiContext) -> JsonResponse:
    payload = run_health_tool({}, cache_dir=ctx.cache_dir, caller="api")
    payload["started_at_utc"] = ctx.started_at_utc
    payload["uptime_sec"] = round(time.monotonic() - ctx.started_at, 2)
    if ctx.bg is not None:
        payload["websocket"] = ctx.bg.status_dict()
    return HTTPStatus.OK, payload


def _handle_watchlist(ctx: _LocalApiContext, qs: Dict[str, List[str]]) -> JsonResponse:
    params = ctx.get_params()
    raw_ex = (qs.get("exchange", [""])[0] or "").strip() or None
    raw_mkt = (qs.get("market", [""])[0] or "").strip() or None
    raw_sym = (qs.get("symbol", [""])[0] or "").strip() or None
    exchange, market = resolve_exchange_and_market(
        raw_sym, exchange=raw_ex, market=raw_mkt, default_market=params["market"],
    )
    tool_args: Dict[str, Any] = {"market": market}
    if raw_ex:
        tool_args["exchange"] = exchange
    if raw_sym:
        tool_args["symbol"] = raw_sym
    payload = run_watchlist_tool(tool_args, cache_dir=ctx.cache_dir)
    payload["cache_limit"] = params["cache_limit"]
    return HTTPStatus.OK, payload


def _handle_summary(ctx: _LocalApiContext, qs: Dict[str, List[str]]) -> JsonResponse:
    params = ctx.get_params()
    raw_sym = qs.get("symbol", [""])[0]
    if not raw_sym:
        return HTTPStatus.BAD_REQUEST, {"error": "Missing 'symbol' parameter."}
    raw_ex = (qs.get("exchange", [""])[0] or "").strip() or None
    raw_mkt = (qs.get("market", [""])[0] or "").strip() or None
    exchange, market = resolve_exchange_and_market(
        raw_sym, exchange=raw_ex, market=raw_mkt, default_market=params["market"],
    )
    raw_ivs = (qs.get("intervals", [""])[0] or "").strip()
    intervals_arg = [s.strip() for s in raw_ivs.split(",") if s.strip()] if raw_ivs else None
    indicators_arg = _parse_indicator_query_params(qs)
    btcpair = _parse_bool_query_param(qs, "btcpair", False)
    closed_only = _parse_bool_query_param(qs, "closed_only", False)
    start_ms, end_ms = _parse_time_query_params(qs)
    as_of_ms = _parse_as_of_query_param(qs)
    payload = run_summary_tool(
        {
            "symbol": raw_sym,
            "intervals": intervals_arg,
            "exchange": exchange,
            "market": market,
            "btcpair": btcpair,
            "closed_only": closed_only,
            "indicators": indicators_arg,
            "start_time": start_ms,
            "end_time": end_ms,
            "as_of": as_of_ms,
        },
        cache_dir=ctx.cache_dir,
        timeout=None,
    )
    return HTTPStatus.OK, payload


def _handle_indicators(ctx: _LocalApiContext, qs: Dict[str, List[str]]) -> JsonResponse:
    params = ctx.get_params()
    raw_sym = qs.get("symbol", [""])[0]
    if not raw_sym:
        return HTTPStatus.BAD_REQUEST, {"error": "Missing 'symbol' parameter."}
    raw_ex = (qs.get("exchange", [""])[0] or "").strip() or None
    raw_mkt = (qs.get("market", [""])[0] or "").strip() or None
    exchange, market = resolve_exchange_and_market(
        raw_sym, exchange=raw_ex, market=raw_mkt, default_market=params["market"],
    )
    default_iv = params["intervals"][0] if params["intervals"] else "1h"
    raw_iv = (qs.get("interval", [default_iv])[0] or default_iv).strip()
    btcpair = _parse_bool_query_param(qs, "btcpair", False)
    closed_only = _parse_bool_query_param(qs, "closed_only", False)
    history = int(qs.get("history", ["1"])[0] or 1)
    ind_spec = _parse_indicator_query_params(qs)
    start_ms, end_ms = _parse_time_query_params(qs)
    as_of_ms = _parse_as_of_query_param(qs)

    payload = run_indicators_tool(
        {
            "symbol": raw_sym,
            "interval": raw_iv,
            "exchange": exchange,
            "market": market,
            "btcpair": btcpair,
            "closed_only": closed_only,
            "history": history,
            "indicators": ind_spec,
            "start_time": start_ms,
            "end_time": end_ms,
            "as_of": as_of_ms,
        },
        cache_dir=ctx.cache_dir,
        timeout=None,
    )
    return HTTPStatus.OK, payload


def _handle_ohlcv(ctx: _LocalApiContext, path: str, qs: Dict[str, List[str]]) -> JsonResponse:
    params = ctx.get_params()
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 4:
        raw_sym = urllib.parse.unquote(parts[2])
        raw_iv = urllib.parse.unquote(parts[3])
    else:
        raw_sym = qs.get("symbol", [""])[0]
        raw_iv = qs.get("interval", [params["intervals"][0] if params["intervals"] else "1h"])[0]

    if not raw_sym:
        return HTTPStatus.BAD_REQUEST, {"error": "Missing 'symbol' parameter."}

    sym = normalize_symbol(raw_sym)
    iv = normalize_interval(raw_iv)
    raw_ex = (qs.get("exchange", [""])[0] or "").strip() or None
    raw_mkt = (qs.get("market", [""])[0] or "").strip() or None
    exchange, market = resolve_exchange_and_market(
        sym, exchange=raw_ex, market=raw_mkt, default_market=params["market"],
    )
    ratio_supported = supports_ratio(market)

    limit = int(qs.get("limit", ["0"])[0] or 0)
    btcpair = _parse_bool_query_param(qs, "btcpair", False)
    closed_only = _parse_bool_query_param(qs, "closed_only", False)
    start_ms, end_ms = _parse_time_query_params(qs)
    as_of_ms = _parse_as_of_query_param(qs)
    if as_of_ms is not None and (start_ms is not None or end_ms is not None):
        return HTTPStatus.BAD_REQUEST, {"error": "'as_of' cannot be combined with 'start_time' or 'end_time'."}
    range_mode = start_ms is not None or end_ms is not None
    bounded = range_mode or as_of_ms is not None
    from_start = False
    if range_mode:
        # In range mode (start_time and/or end_time), ignore limit and return the full range.
        limit = 0
    elif as_of_ms is not None and limit <= 0:
        # In replay mode (as_of), default limit to 100 trailing candles.
        limit = 100
    start_arg = str(start_ms) if start_ms is not None else None
    end_arg = str(end_ms) if end_ms is not None else None
    vs_raw = (qs.get("vs", [""])[0] or "").strip()
    fmt = (qs.get("format", ["full"])[0] or "full").strip().lower()
    if fmt not in ("full", "compact"):
        return HTTPStatus.BAD_REQUEST, {"error": "format must be 'full' or 'compact'."}

    if btcpair:
        if not ratio_supported:
            return HTTPStatus.BAD_REQUEST, {"error": f"btcpair is not supported for {exchange} ({market})."}
        eff_limit = 0 if range_mode else (limit if limit > 0 else 100)
        pair = read_cached_pair(
            symbol=sym,
            interval=iv,
            market=market,
            limit=None if closed_only else eff_limit,
            cache_dir=ctx.cache_dir,
            start_time=start_arg,
            end_time=end_arg,
            as_of_ms=as_of_ms,
        )
        if pair["coin_usdt"] is None and pair["coin_btc"] is None:
            return HTTPStatus.NOT_FOUND, {"error": f"No cached candles for {sym} {iv} ({market})."}
        usdt_window = _apply_ohlcv_window(pair["coin_usdt"], eff_limit, closed_only, from_start=from_start)
        btc_window = _apply_ohlcv_window(pair["coin_btc"], eff_limit, closed_only, from_start=from_start)
        coin_usdt = (
            compact_ohlcv_payload(usdt_window)
            if fmt == "compact" and usdt_window is not None
            else usdt_window
        )
        coin_btc = (
            compact_ohlcv_payload(btc_window)
            if fmt == "compact" and btc_window is not None
            else btc_window
        )
        body: Dict[str, Any] = {
            "symbol": sym,
            "interval": iv,
            "exchange": exchange,
            "market": market,
            "btcpair": True,
            "closed_only": closed_only,
            "format": fmt,
            "coin_usdt": coin_usdt,
            "coin_btc": coin_btc,
        }
        if as_of_ms is not None:
            body["as_of"] = ms_to_iso(as_of_ms)
        return HTTPStatus.OK, body

    read_limit = None if closed_only else (limit if limit > 0 else None)
    if vs_raw:
        if not ratio_supported:
            return HTTPStatus.BAD_REQUEST, {"error": f"Ratio ('vs') is not supported for {exchange} ({market})."}
        den = normalize_symbol(vs_raw)
        res = None
        if not bounded and ctx.bg is not None and ctx.bg.running:
            res = ctx.bg.get_live_ratio_candles(market, sym, den, iv, limit=read_limit)
            if res is not None and read_limit is not None and len(res.get("candles", [])) < read_limit:
                res = None
        if res is None:
            num_res = read_analysis_series(
                symbol=sym, interval=iv, market=market, cache_dir=ctx.cache_dir, limit=read_limit,
                start_time=start_arg, end_time=end_arg, as_of_ms=as_of_ms, timeout=None,
            )
            den_res = read_analysis_series(
                symbol=den, interval=iv, market=market, cache_dir=ctx.cache_dir, limit=read_limit,
                start_time=start_arg, end_time=end_arg, as_of_ms=as_of_ms, timeout=None,
            )
            if num_res and den_res:
                res = _compute_ratio_result(num_res, den_res)
                if as_of_ms is not None:
                    res["meta"]["as_of_utc"] = ms_to_iso(as_of_ms)
        if res is None:
            return HTTPStatus.NOT_FOUND, {"error": f"No cached ratio for {sym}/{den} {iv} ({market})."}
        res = _apply_ohlcv_window(res, limit, closed_only, from_start=from_start)
        assert res is not None
        payload = compact_ohlcv_payload(res) if fmt == "compact" else res
        if as_of_ms is not None:
            payload["as_of"] = ms_to_iso(as_of_ms)
        return HTTPStatus.OK, payload

    res = None
    if not bounded and ctx.bg is not None and ctx.bg.running:
        res = ctx.bg.get_live_candles(market, sym, iv, limit=read_limit)
        if res is not None and read_limit is not None and len(res.get("candles", [])) < read_limit:
            res = None
    if res is None:
        res = read_analysis_series(
            symbol=sym,
            interval=iv,
            market=market,
            cache_dir=ctx.cache_dir,
            limit=read_limit,
            start_time=start_arg,
            end_time=end_arg,
            as_of_ms=as_of_ms,
            timeout=None,
        )
    if res is None:
        return HTTPStatus.NOT_FOUND, {"error": f"No cached candles for {sym} {iv} ({market})."}
    res = _apply_ohlcv_window(res, limit, closed_only, from_start=from_start)
    assert res is not None
    payload = compact_ohlcv_payload(res) if fmt == "compact" else res
    if as_of_ms is not None:
        payload["as_of"] = ms_to_iso(as_of_ms)
    return HTTPStatus.OK, payload


def dispatch_get(ctx: _LocalApiContext, path: str, qs: Dict[str, List[str]]) -> JsonResponse:
    """Route a GET request path and query string to the matching handler."""
    if path == "/":
        return _handle_index()
    if path in ("/health", "/api/health"):
        return _handle_health(ctx)
    if path == "/api/watchlist":
        return _handle_watchlist(ctx, qs)
    if path == "/api/summary":
        return _handle_summary(ctx, qs)
    if path == "/api/indicators":
        return _handle_indicators(ctx, qs)
    if path == "/api/ohlcv" or path.startswith("/api/ohlcv/"):
        return _handle_ohlcv(ctx, path, qs)
    return HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"}
