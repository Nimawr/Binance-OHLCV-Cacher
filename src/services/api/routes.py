"""Route handlers and query-parameter parsing for the local REST API."""

from __future__ import annotations

import time
import urllib.parse
from http import HTTPStatus
from typing import Any, Dict, List, Tuple

from core.cache import read_cached_ohlcv, read_cached_ratio_ohlcv, sync_ratio_to_cache
from core.config import APP_VERSION, normalize_interval, normalize_symbol
from core.formatters import compact_ohlcv_payload
from services.mcp.tools._common import read_cached_pair
from services.mcp.tools.get_indicators import run as run_indicators_tool
from services.mcp.tools.get_multi_timeframe_summary import run as run_summary_tool
from services.mcp.tools.get_watchlist import run as run_watchlist_tool
from services.mcp.tools.health import run as run_health_tool
from .context import _LocalApiContext

JsonResponse = Tuple[HTTPStatus, Dict[str, Any]]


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
            "GET /api/ohlcv?symbol=BTCUSDT&interval=1h&market=futures&limit=100&vs=&btcpair=0&format=full",
            "GET /api/ohlcv/<symbol>/<interval>",
            "GET /api/summary?symbol=BTCUSDT&intervals=15m,1h,4h&btcpair=0&market=futures",
            "GET /api/indicators?symbol=BTCUSDT&interval=1h&ema=9,21&sma=50,200&macd=12,26,9&history=1",
        ],
    }


def _handle_health(ctx: _LocalApiContext) -> JsonResponse:
    payload = run_health_tool({}, cache_dir=ctx.cache_dir)
    payload["started_at_utc"] = ctx.started_at_utc
    payload["uptime_sec"] = round(time.monotonic() - ctx.started_at, 2)
    if ctx.bg is not None:
        payload["websocket"] = ctx.bg.status_dict()
    return HTTPStatus.OK, payload


def _handle_watchlist(ctx: _LocalApiContext, qs: Dict[str, List[str]]) -> JsonResponse:
    params = ctx.get_params()
    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
    payload = run_watchlist_tool({"market": market}, cache_dir=ctx.cache_dir)
    payload["cache_limit"] = params["cache_limit"]
    return HTTPStatus.OK, payload


def _handle_summary(ctx: _LocalApiContext, qs: Dict[str, List[str]]) -> JsonResponse:
    params = ctx.get_params()
    raw_sym = qs.get("symbol", [""])[0]
    if not raw_sym:
        return HTTPStatus.BAD_REQUEST, {"error": "Missing 'symbol' parameter."}
    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
    raw_ivs = (qs.get("intervals", [""])[0] or "").strip()
    intervals_arg = [s.strip() for s in raw_ivs.split(",") if s.strip()] if raw_ivs else None
    indicators_arg = _parse_indicator_query_params(qs)
    btcpair = qs.get("btcpair", ["0"])[0].lower() in ("1", "true", "yes")
    payload = run_summary_tool(
        {
            "symbol": raw_sym,
            "intervals": intervals_arg,
            "market": market,
            "btcpair": btcpair,
            "indicators": indicators_arg,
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
    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
    default_iv = params["intervals"][0] if params["intervals"] else "1h"
    raw_iv = (qs.get("interval", [default_iv])[0] or default_iv).strip()
    btcpair = qs.get("btcpair", ["0"])[0].lower() in ("1", "true", "yes")
    history = int(qs.get("history", ["1"])[0] or 1)
    ind_spec = _parse_indicator_query_params(qs)

    payload = run_indicators_tool(
        {
            "symbol": raw_sym,
            "interval": raw_iv,
            "market": market,
            "btcpair": btcpair,
            "history": history,
            "indicators": ind_spec,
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
    market = (qs.get("market", [params["market"]])[0] or params["market"]).lower()
    if market not in ("spot", "futures"):
        return HTTPStatus.BAD_REQUEST, {"error": "market must be 'spot' or 'futures'."}

    limit = int(qs.get("limit", ["0"])[0] or 0)
    btcpair = qs.get("btcpair", ["0"])[0].lower() in ("1", "true", "yes")
    vs_raw = (qs.get("vs", [""])[0] or "").strip()
    fmt = (qs.get("format", ["full"])[0] or "full").strip().lower()
    if fmt not in ("full", "compact"):
        return HTTPStatus.BAD_REQUEST, {"error": "format must be 'full' or 'compact'."}

    if btcpair:
        eff_limit = limit if limit > 0 else 100
        pair = read_cached_pair(
            symbol=sym,
            interval=iv,
            market=market,
            limit=eff_limit,
            cache_dir=ctx.cache_dir,
        )
        if pair["coin_usdt"] is None and pair["coin_btc"] is None:
            return HTTPStatus.NOT_FOUND, {"error": f"No cached candles for {sym} {iv} ({market})."}
        coin_usdt = (
            compact_ohlcv_payload(pair["coin_usdt"])
            if fmt == "compact" and pair["coin_usdt"] is not None
            else pair["coin_usdt"]
        )
        coin_btc = (
            compact_ohlcv_payload(pair["coin_btc"])
            if fmt == "compact" and pair["coin_btc"] is not None
            else pair["coin_btc"]
        )
        return HTTPStatus.OK, {
            "symbol": sym,
            "interval": iv,
            "market": market,
            "btcpair": True,
            "format": fmt,
            "coin_usdt": coin_usdt,
            "coin_btc": coin_btc,
        }

    if vs_raw:
        den = normalize_symbol(vs_raw)
        res = read_cached_ratio_ohlcv(
            numerator=sym,
            denominator=den,
            interval=iv,
            market=market,
            cache_dir=ctx.cache_dir,
            limit=limit if limit > 0 else None,
        )
        if res is None and den == "BTCUSDT":
            sync_ratio_to_cache(
                numerator=sym,
                denominator="BTCUSDT",
                interval=iv,
                market=market,
                cache_dir=ctx.cache_dir,
            )
            res = read_cached_ratio_ohlcv(
                numerator=sym,
                denominator=den,
                interval=iv,
                market=market,
                cache_dir=ctx.cache_dir,
                limit=limit if limit > 0 else None,
            )
        if res is None:
            return HTTPStatus.NOT_FOUND, {"error": f"No cached ratio for {sym}/{den} {iv} ({market})."}
        return HTTPStatus.OK, compact_ohlcv_payload(res) if fmt == "compact" else res

    res = read_cached_ohlcv(
        symbol=sym,
        interval=iv,
        market=market,
        cache_dir=ctx.cache_dir,
        limit=limit if limit > 0 else None,
    )
    if res is None:
        return HTTPStatus.NOT_FOUND, {"error": f"No cached candles for {sym} {iv} ({market})."}
    return HTTPStatus.OK, compact_ohlcv_payload(res) if fmt == "compact" else res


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
