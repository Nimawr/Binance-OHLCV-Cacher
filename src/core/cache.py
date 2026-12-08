"""Local JSON cache, incremental delta sync, ratio caching, and watchlist state."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from network.rest import _build_meta, _compute_ratio_result, fetch_ohlcv
from .config import (
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_LIMIT,
    DEFAULT_SYNC_INTERVALS,
    _interval_to_ms,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
    parse_intervals_arg,
    parse_time_to_ms,
)

def _cache_file_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return Path(cache_dir) / market.strip().lower() / normalize_symbol(symbol) / f"{normalize_interval(interval)}.json"


def _ratio_cache_file_path(
    cache_dir: str,
    market: str,
    numerator: str,
    denominator: str,
    interval: str,
) -> Path:
    return (
        Path(cache_dir)
        / market.strip().lower()
        / normalize_symbol(numerator)
        / f"vs_{normalize_symbol(denominator)}"
        / f"{normalize_interval(interval)}.json"
    )


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path = path.parent / tmp_name
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    os.replace(tmp_path, path)


def _read_cache_json_file(path: Path, limit: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or "candles" not in data or "meta" not in data:
            return None
        if limit is not None and limit > 0:
            return _slice_result(data, limit)
        return data
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return None


def read_cached_ohlcv(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    limit: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Read cached OHLCV JSON for (market, symbol, interval) if present and valid."""
    return _read_cache_json_file(_cache_file_path(cache_dir, market, symbol, interval), limit=limit)


def read_cached_ratio_ohlcv(
    numerator: str,
    denominator: str = "BTCUSDT",
    interval: str = "1h",
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    limit: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Read cached synthetic ratio JSON for (market, numerator/denominator, interval) if present."""
    path = _ratio_cache_file_path(cache_dir, market, numerator, denominator, interval)
    return _read_cache_json_file(path, limit=limit)


def sync_ratio_to_cache(
    numerator: str,
    denominator: str = "BTCUSDT",
    interval: str = "1h",
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Path]:
    """Compute synthetic ratio from cached numerator & denominator OHLCV and write it to disk."""
    num_sym = normalize_symbol(numerator)
    den_sym = normalize_symbol(denominator)
    iv = normalize_interval(interval)
    if num_sym == den_sym:
        return None
    num_res = read_cached_ohlcv(num_sym, iv, market=market, cache_dir=cache_dir)
    den_res = read_cached_ohlcv(den_sym, iv, market=market, cache_dir=cache_dir)
    if not num_res or not den_res:
        return None
    ratio_res = _compute_ratio_result(num_res, den_res)
    out_path = _ratio_cache_file_path(cache_dir, market, num_sym, den_sym, iv)
    _atomic_write_json(out_path, ratio_res)
    return out_path


def detect_candle_gaps(
    candles: Sequence[Dict[str, Any]],
    interval: str,
) -> List[Tuple[int, int, int]]:
    """
    Detect missing candle intervals in a sorted list of candles.
    Returns a list of (gap_start_ms, gap_end_ms, missing_count).
    Skips strict gap checks for variable-length '1M' monthly candles unless > 35 days.
    """
    if len(candles) < 2:
        return []
    norm_iv = normalize_interval(interval)
    step_ms = _interval_to_ms(norm_iv)
    tolerance_ms = int(step_ms * 1.2) if norm_iv == "1M" else step_ms

    gaps: List[Tuple[int, int, int]] = []
    for idx in range(1, len(candles)):
        prev_ts = int(candles[idx - 1]["timestamp"])
        curr_ts = int(candles[idx]["timestamp"])
        diff = curr_ts - prev_ts
        if diff > tolerance_ms:
            missing = max(1, (diff // step_ms) - 1)
            gap_start = prev_ts + step_ms
            gap_end = curr_ts - step_ms
            if gap_start <= gap_end:
                gaps.append((gap_start, gap_end, missing))
    return gaps


def _backfill_gaps_for_candles(
    merged_by_ts: Dict[int, Dict[str, Any]],
    symbol: str,
    interval: str,
    market: str,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> int:
    """Fetch missing candles for any detected gaps and merge them into merged_by_ts."""
    if len(merged_by_ts) < 2:
        return 0
    ordered = [merged_by_ts[ts] for ts in sorted(merged_by_ts.keys())]
    gaps = detect_candle_gaps(ordered, interval)
    if not gaps:
        return 0

    step_ms = _interval_to_ms(interval)
    healed = 0
    for gap_start, gap_end, missing_count in gaps:
        req_limit = max(missing_count + 2, 10)
        try:
            gap_res = fetch_ohlcv(
                symbol=symbol,
                interval=interval,
                limit=req_limit,
                market=market,
                start_time=str(gap_start),
                end_time=str(gap_end + step_ms),
                timeout=timeout,
                proxy=proxy,
            )
            for c in gap_res.get("candles", []):
                ts = int(c["timestamp"])
                if ts not in merged_by_ts:
                    healed += 1
                merged_by_ts[ts] = c
        except Exception:
            continue
    return healed


def sync_ohlcv_to_cache(
    symbol: str,
    interval: str = "1h",
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    cache_limit: int = DEFAULT_CACHE_LIMIT,
    max_age_sec: Optional[float] = None,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """
    Incrementally sync (symbol, interval, market) to local JSON cache,
    including automatic gap detection and REST backfill.
    `cache_limit <= 0` means unlimited retention (initial seed uses DEFAULT_CACHE_LIMIT).
    Returns (full_cached_result, status) where status is 'fresh_cache', 'seeded', or 'updated(+N)'.
    """
    norm_symbol = normalize_symbol(symbol)
    norm_interval = normalize_interval(interval)
    market_key = market.strip().lower()
    path = _cache_file_path(cache_dir, market_key, norm_symbol, norm_interval)

    existing = read_cached_ohlcv(norm_symbol, norm_interval, market=market_key, cache_dir=cache_dir)
    now_ms = int(time.time() * 1000)
    seed_limit = cache_limit if cache_limit > 0 else DEFAULT_CACHE_LIMIT
    min_fresh_len = min(cache_limit, 50) if cache_limit > 0 else 50

    if existing and existing["candles"]:
        fetched_ms = existing["meta"].get("fetched_at_ms", 0)
        if max_age_sec is not None and len(existing["candles"]) >= min_fresh_len:
            if (now_ms - fetched_ms) <= max_age_sec * 1000 and not detect_candle_gaps(existing["candles"], norm_interval):
                return existing, "fresh_cache"

    # Full seed if missing or fewer candles than requested cache_limit (when bounded)
    if not existing or not existing["candles"] or (cache_limit > 0 and len(existing["candles"]) < cache_limit):
        result = fetch_ohlcv(
            symbol=norm_symbol,
            interval=norm_interval,
            limit=seed_limit,
            market=market_key,
            timeout=timeout,
            proxy=proxy,
        )
        _atomic_write_json(path, result)
        return result, f"seeded({len(result['candles'])})"

    # Incremental delta sync starting from the last cached candle timestamp
    existing_candles = existing["candles"]
    last_ts = int(existing_candles[-1]["timestamp"])
    delta = fetch_ohlcv(
        symbol=norm_symbol,
        interval=norm_interval,
        limit=1500 if market_key == "futures" else 1000,
        market=market_key,
        start_time=str(last_ts),
        timeout=timeout,
        proxy=proxy,
    )

    delta_candles = delta["candles"]
    merged_by_ts: Dict[int, Dict[str, Any]] = {int(c["timestamp"]): c for c in existing_candles}

    # If the gap at the tail was huge and capped at 1000/1500, fall back to clean rolling seed
    if len(delta_candles) >= (1500 if market_key == "futures" else 1000):
        result = fetch_ohlcv(
            symbol=norm_symbol,
            interval=norm_interval,
            limit=seed_limit,
            market=market_key,
            timeout=timeout,
            proxy=proxy,
        )
        _atomic_write_json(path, result)
        return result, f"reseeded({len(result['candles'])})"

    new_count = 0
    for c in delta_candles:
        ts = int(c["timestamp"])
        if ts not in merged_by_ts:
            new_count += 1
        merged_by_ts[ts] = c

    healed_count = _backfill_gaps_for_candles(
        merged_by_ts,
        symbol=norm_symbol,
        interval=norm_interval,
        market=market_key,
        timeout=timeout,
        proxy=proxy,
    )

    if not delta_candles and healed_count == 0:
        # Still refresh fetched_at_ms so max_age_sec knows we checked
        existing["meta"]["fetched_at_utc"] = ms_to_iso(now_ms)
        existing["meta"]["fetched_at_ms"] = now_ms
        _atomic_write_json(path, existing)
        return existing, "updated(+0)"

    # Any candle strictly older than the latest candle is guaranteed closed
    sorted_ts = sorted(merged_by_ts.keys())
    if cache_limit > 0 and len(sorted_ts) > cache_limit:
        sorted_ts = sorted_ts[-cache_limit:]
    merged_candles = [merged_by_ts[ts] for ts in sorted_ts]
    for c in merged_candles[:-1]:
        c["is_closed"] = True

    used_endpoint = delta["meta"].get("endpoint", existing["meta"].get("endpoint", ""))
    meta = _build_meta(merged_candles, market_key, used_endpoint, norm_symbol, norm_interval, now_ms)
    updated_result = {"meta": meta, "candles": merged_candles}
    _atomic_write_json(path, updated_result)
    status = f"updated(+{new_count}, healed +{healed_count})" if healed_count > 0 else f"updated(+{new_count})"
    return updated_result, status


def sync_watchlist(
    symbols: Sequence[str],
    intervals: Sequence[str] = DEFAULT_SYNC_INTERVALS,
    market: str = "futures",
    cache_ratio: bool = True,
    cache_dir: str = DEFAULT_CACHE_DIR,
    cache_limit: int = DEFAULT_CACHE_LIMIT,
    timeout: int = 15,
    proxy: Optional[str] = None,
    pairs: Optional[Sequence[Tuple[str, str]]] = None,
    pacing_sec: float = 0.12,
) -> Dict[str, Any]:
    """
    Sync multiple symbols across multiple timeframes into data/<market>/<SYMBOL>/<tf>.json.
    Prioritizes smaller timeframes first and paces REST requests to avoid 429 burst limits.
    """
    norm_symbols: List[str] = []
    for raw in symbols:
        for part in str(raw).split(","):
            p = part.strip()
            if not p:
                continue
            sym = normalize_symbol(p)
            if sym not in norm_symbols:
                norm_symbols.append(sym)

    norm_intervals = [normalize_interval(iv) for iv in intervals]
    if pairs is not None:
        tasks = [(normalize_symbol(s), normalize_interval(iv)) for s, iv in pairs]
        for s, _ in tasks:
            if s not in norm_symbols:
                norm_symbols.append(s)
    else:
        tasks = [(sym, iv) for sym in norm_symbols for iv in norm_intervals]

    # Prioritize smaller timeframes first (1m, 5m, 15m, 1h, 4h, ...)
    tasks.sort(key=lambda item: _interval_to_ms(item[1]))

    results: Dict[str, Dict[str, Any]] = {}
    errors: List[Dict[str, str]] = []

    def _run_one(sym: str, iv: str, delay_sec: float) -> Tuple[str, str, Dict[str, Any], str]:
        if delay_sec > 0:
            time.sleep(delay_sec)
        res, status = sync_ohlcv_to_cache(
            symbol=sym,
            interval=iv,
            market=market,
            cache_dir=cache_dir,
            cache_limit=cache_limit,
            timeout=timeout,
            proxy=proxy,
        )
        return sym, iv, res, status

    max_workers = min(3, max(1, len(tasks)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {
            pool.submit(_run_one, sym, iv, idx * pacing_sec if idx < max_workers else 0.0): (sym, iv)
            for idx, (sym, iv) in enumerate(tasks)
        }
        for fut in concurrent.futures.as_completed(future_map):
            sym, iv = future_map[fut]
            try:
                _, _, res, status = fut.result()
                if pacing_sec > 0:
                    time.sleep(pacing_sec / max_workers)
                meta = res["meta"]
                results.setdefault(sym, {})[iv] = {
                    "status": status,
                    "count": meta.get("count", 0),
                    "latest_close": meta.get("latest_close"),
                    "end_utc": meta.get("end_utc"),
                    "closed": meta.get("latest_candle_closed"),
                    "file": str(_cache_file_path(cache_dir, market, sym, iv)),
                }
            except Exception as exc:
                errors.append({"symbol": sym, "interval": iv, "error": str(exc)})

    ratios_cached = 0
    if cache_ratio and "BTCUSDT" in norm_symbols:
        for sym in norm_symbols:
            if sym == "BTCUSDT":
                continue
            for iv in norm_intervals:
                try:
                    ratio_path = sync_ratio_to_cache(
                        numerator=sym,
                        denominator="BTCUSDT",
                        interval=iv,
                        market=market,
                        cache_dir=cache_dir,
                    )
                    if ratio_path is not None:
                        ratios_cached += 1
                        if sym in results and iv in results[sym]:
                            results[sym][iv]["ratio_file"] = str(ratio_path)
                except Exception as exc:
                    errors.append({"symbol": f"{sym}/BTCUSDT", "interval": iv, "error": str(exc)})

    return {
        "synced_at_utc": ms_to_iso(int(time.time() * 1000)),
        "market": market.strip().lower(),
        "cache_dir": str(Path(cache_dir) / market.strip().lower()),
        "symbols": norm_symbols,
        "intervals": norm_intervals,
        "ratios_cached": ratios_cached,
        "results": results,
        "errors": errors,
    }


def _slice_result(result: Dict[str, Any], limit: int) -> Dict[str, Any]:
    candles = result["candles"]
    if limit <= 0 or len(candles) <= limit:
        return result
    sliced = candles[-limit:]
    meta = dict(result["meta"])
    meta["count"] = len(sliced)
    if sliced:
        first_open = sliced[0]["open"]
        last_close = sliced[-1]["close"]
        pct_change = ((last_close - first_open) / first_open * 100.0) if first_open else 0.0
        meta.update(
            {
                "start_utc": sliced[0]["datetime_utc"],
                "end_utc": sliced[-1]["datetime_utc"],
                "latest_close": last_close,
                "latest_candle_closed": sliced[-1]["is_closed"],
                "period_high": max(c["high"] for c in sliced),
                "period_low": min(c["low"] for c in sliced),
                "period_change_pct": round(pct_change, 4),
            }
        )
    return {"meta": meta, "candles": sliced}


def _get_ohlcv_smart(
    symbol: str,
    interval: str,
    limit: int,
    market: str,
    start_time: Optional[str],
    end_time: Optional[str],
    timeout: int,
    proxy: Optional[str],
    cache_dir: str,
    cache_limit: int,
    from_cache: bool,
    no_cache: bool,
    max_age_sec: Optional[float],
) -> Dict[str, Any]:
    """Fetch OHLCV using local cache / incremental sync unless disabled or historical range requested."""
    if from_cache:
        cached = read_cached_ohlcv(symbol, interval, market=market, cache_dir=cache_dir, limit=limit)
        if cached is None:
            path = _cache_file_path(cache_dir, market, symbol, interval)
            raise FileNotFoundError(
                f"Cache miss for {normalize_symbol(symbol)} {interval} ({market}) at {path}. "
                f"Run with --sync first or omit --from-cache."
            )
        return cached

    if no_cache or start_time is not None or end_time is not None:
        return fetch_ohlcv(
            symbol=symbol,
            interval=interval,
            limit=limit,
            market=market,
            start_time=start_time,
            end_time=end_time,
            timeout=timeout,
            proxy=proxy,
        )

    effective_cache_limit = 0 if cache_limit <= 0 else max(cache_limit, limit)
    full_res, _ = sync_ohlcv_to_cache(
        symbol=symbol,
        interval=interval,
        market=market,
        cache_dir=cache_dir,
        cache_limit=effective_cache_limit,
        max_age_sec=max_age_sec,
        timeout=timeout,
        proxy=proxy,
    )
    return _slice_result(full_res, limit)


# ---------------------------------------------------------------------------
# Ratio & 3-in-1 Bundle
# ---------------------------------------------------------------------------

def fetch_ratio_ohlcv(
    numerator: str,
    denominator: str = "BTCUSDT",
    interval: str = "1h",
    limit: int = 100,
    market: str = "futures",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    timeout: int = 15,
    proxy: Optional[str] = None,
    cache_dir: str = DEFAULT_CACHE_DIR,
    cache_limit: int = DEFAULT_CACHE_LIMIT,
    from_cache: bool = False,
    no_cache: bool = False,
    max_age_sec: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute synthetic ratio OHLCV candles by dividing `numerator` by `denominator` (in parallel)."""
    num_sym = normalize_symbol(numerator)
    den_sym = normalize_symbol(denominator)
    if num_sym == den_sym:
        raise ValueError(f"Cannot compute synthetic ratio of {num_sym} divided by itself.")

    if from_cache and start_time is None and end_time is None:
        cached_ratio = read_cached_ratio_ohlcv(
            numerator=num_sym,
            denominator=den_sym,
            interval=interval,
            market=market,
            cache_dir=cache_dir,
            limit=limit,
        )
        if cached_ratio is not None and len(cached_ratio.get("candles", [])) >= limit:
            return cached_ratio

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_num = pool.submit(
            _get_ohlcv_smart,
            num_sym, interval, limit, market, start_time, end_time,
            timeout, proxy, cache_dir, cache_limit, from_cache, no_cache, max_age_sec,
        )
        f_den = pool.submit(
            _get_ohlcv_smart,
            den_sym, interval, limit, market, start_time, end_time,
            timeout, proxy, cache_dir, cache_limit, from_cache, no_cache, max_age_sec,
        )
        num_res = f_num.result()
        den_res = f_den.result()

    return _compute_ratio_result(num_res, den_res)


def fetch_bundle_ohlcv(
    symbol: str,
    interval: str = "1h",
    limit: int = 100,
    market: str = "futures",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    timeout: int = 15,
    proxy: Optional[str] = None,
    cache_dir: str = DEFAULT_CACHE_DIR,
    cache_limit: int = DEFAULT_CACHE_LIMIT,
    from_cache: bool = False,
    no_cache: bool = False,
    max_age_sec: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Fetch COINUSDT, BTCUSDT, and synthetic COINUSDT/BTCUSDT in parallel.
    Returns {"meta": ..., "coin": ..., "btc": ..., "ratio": ...}.
    """
    coin_sym = normalize_symbol(symbol)
    btc_sym = "BTCUSDT"
    if coin_sym == btc_sym:
        raise ValueError("Cannot use --with-btc with BTCUSDT itself.")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_coin = pool.submit(
            _get_ohlcv_smart,
            coin_sym, interval, limit, market, start_time, end_time,
            timeout, proxy, cache_dir, cache_limit, from_cache, no_cache, max_age_sec,
        )
        f_btc = pool.submit(
            _get_ohlcv_smart,
            btc_sym, interval, limit, market, start_time, end_time,
            timeout, proxy, cache_dir, cache_limit, from_cache, no_cache, max_age_sec,
        )
        coin_res = f_coin.result()
        btc_res = f_btc.result()

    ratio_res = _compute_ratio_result(coin_res, btc_res)

    return {
        "meta": {
            "exchange": "binance",
            "market": coin_res["meta"]["market"],
            "interval": coin_res["meta"]["interval"],
            "bundle": True,
            "symbols": [coin_sym, btc_sym, ratio_res["meta"]["symbol"]],
            "fetched_at_utc": coin_res["meta"]["fetched_at_utc"],
        },
        "coin": coin_res,
        "btc": btc_res,
        "ratio": ratio_res,
    }


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def _watchlist_file_path(cache_dir: str) -> Path:
    return Path(cache_dir) / "state.json"


def _discover_cached_symbols(cache_dir: str, market: str) -> List[str]:
    market_dir = Path(cache_dir) / market.strip().lower()
    if not market_dir.is_dir():
        return []
    symbols: List[str] = []
    for entry in sorted(market_dir.iterdir()):
        if entry.is_dir() and any(entry.glob("*.json")):
            symbols.append(entry.name.upper())
    if "BTCUSDT" in symbols:
        symbols.remove("BTCUSDT")
        symbols.insert(0, "BTCUSDT")
    return symbols


def _load_interactive_state(cache_dir: str, args: argparse.Namespace, market_explicit: bool) -> Dict[str, Any]:
    wl_path = _watchlist_file_path(cache_dir)
    if wl_path.exists():
        try:
            with open(wl_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                market = args.market if market_explicit else str(data.get("market") or args.market).lower()
                if market not in ("spot", "futures"):
                    market = "futures"
                intervals = list(parse_intervals_arg(args.intervals)) if args.intervals else [
                    normalize_interval(iv) for iv in data.get("intervals", DEFAULT_SYNC_INTERVALS)
                ]
                symbols = []
                for s in data.get("symbols", []):
                    sym = normalize_symbol(str(s))
                    if sym not in symbols:
                        symbols.append(sym)
                refresh_mode = str(data.get("ui_refresh_mode") or "timer").lower()
                if refresh_mode not in ("ws", "timer", "manual"):
                    refresh_mode = "timer"
                try:
                    refresh_sec = float(data.get("ui_refresh_sec", 1.0))
                except (TypeError, ValueError):
                    refresh_sec = 1.0
                refresh_sec = max(0.1, min(3600.0, refresh_sec))
                try:
                    raw_limit = data.get("cache_limit", getattr(args, "cache_limit", DEFAULT_CACHE_LIMIT))
                    cache_limit = int(raw_limit)
                except (TypeError, ValueError):
                    cache_limit = DEFAULT_CACHE_LIMIT
                if cache_limit < 0:
                    cache_limit = 0
                try:
                    api_port = int(data.get("api_port", 8080))
                except (TypeError, ValueError):
                    api_port = 8080
                if not (1 <= api_port <= 65535):
                    api_port = 8080
                try:
                    mcp_port = int(data.get("mcp_port", 8081))
                except (TypeError, ValueError):
                    mcp_port = 8081
                if not (1 <= mcp_port <= 65535):
                    mcp_port = 8081
                return {
                    "market": market,
                    "intervals": intervals,
                    "cache_ratio": bool(data.get("cache_ratio", True)),
                    "auto_start_bg": bool(data.get("auto_start_bg", False)),
                    "show_home_status": bool(data.get("show_home_status", True)),
                    "ui_refresh_mode": refresh_mode,
                    "ui_refresh_sec": refresh_sec,
                    "cache_limit": cache_limit,
                    "api_port": api_port,
                    "api_enabled": bool(data.get("api_enabled", False)),
                    "mcp_port": mcp_port,
                    "mcp_enabled": bool(data.get("mcp_enabled", False)),
                    "ws_enabled": bool(data.get("ws_enabled", True)),
                    "daemon_mode": bool(data.get("daemon_mode", False)),
                    "symbols": symbols,
                }
        except Exception:
            pass

    # First-time initialization: prefer market that already has cached data if --market wasn't passed
    market = args.market
    if not market_explicit:
        futures_syms = _discover_cached_symbols(cache_dir, "futures")
        spot_syms = _discover_cached_symbols(cache_dir, "spot")
        if futures_syms and not spot_syms:
            market = "futures"
        elif not futures_syms and not spot_syms:
            market = "futures"

    symbols = _discover_cached_symbols(cache_dir, market)
    intervals = list(parse_intervals_arg(args.intervals))
    state = {
        "market": market,
        "intervals": intervals,
        "cache_ratio": True,
        "auto_start_bg": False,
        "show_home_status": True,
        "ui_refresh_mode": "timer",
        "ui_refresh_sec": 1.0,
        "cache_limit": int(getattr(args, "cache_limit", DEFAULT_CACHE_LIMIT)),
        "api_port": 8080,
        "api_enabled": False,
        "mcp_port": 8081,
        "mcp_enabled": False,
        "ws_enabled": True,
        "daemon_mode": False,
        "symbols": symbols,
    }
    _save_interactive_state(cache_dir, state)
    return state


def _save_interactive_state(cache_dir: str, state: Dict[str, Any]) -> None:
    payload = {
        "updated_at_utc": ms_to_iso(int(time.time() * 1000)),
        "market": state["market"],
        "intervals": state["intervals"],
        "cache_ratio": state.get("cache_ratio", True),
        "auto_start_bg": bool(state.get("auto_start_bg", False)),
        "show_home_status": bool(state.get("show_home_status", True)),
        "ui_refresh_mode": str(state.get("ui_refresh_mode", "timer")),
        "ui_refresh_sec": float(state.get("ui_refresh_sec", 1.0)),
        "cache_limit": int(state.get("cache_limit", DEFAULT_CACHE_LIMIT)),
        "api_port": int(state.get("api_port", 8080)),
        "api_enabled": bool(state.get("api_enabled", False)),
        "mcp_port": int(state.get("mcp_port", 8081)),
        "mcp_enabled": bool(state.get("mcp_enabled", False)),
        "ws_enabled": bool(state.get("ws_enabled", True)),
        "daemon_mode": bool(state.get("daemon_mode", False)),
        "symbols": state["symbols"],
    }
    _atomic_write_json(_watchlist_file_path(cache_dir), payload)


def format_bytes(num_bytes: int) -> str:
    """Format byte count into a human-readable string."""
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{int(num_bytes)} B"


def get_cache_stats(
    cache_dir: str = DEFAULT_CACHE_DIR,
    market: Optional[str] = None,
    watchlist_symbols: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Compute file counts, disk usage, and orphaned symbol directories under cache_dir."""
    root = Path(cache_dir)
    total_files = 0
    total_bytes = 0
    market_files = 0
    market_bytes = 0
    orphaned_symbols: List[str] = []
    orphaned_files = 0
    orphaned_bytes = 0

    if root.is_dir():
        for dirpath, _, filenames in os.walk(root):
            for fname in filenames:
                if not fname.endswith(".json") or fname in ("state.json",):
                    continue
                fp = Path(dirpath) / fname
                try:
                    sz = fp.stat().st_size
                except OSError:
                    sz = 0
                total_files += 1
                total_bytes += sz

        if market:
            mkt_dir = root / market.strip().lower()
            keep_set = {normalize_symbol(s) for s in (watchlist_symbols or [])}
            if mkt_dir.is_dir():
                for sym_dir in sorted(mkt_dir.iterdir()):
                    if not sym_dir.is_dir():
                        continue
                    sym_files = 0
                    sym_bytes = 0
                    for dp, _, fns in os.walk(sym_dir):
                        for fn in fns:
                            if not fn.endswith(".json"):
                                continue
                            fp = Path(dp) / fn
                            try:
                                sz = fp.stat().st_size
                            except OSError:
                                sz = 0
                            sym_files += 1
                            sym_bytes += sz
                    market_files += sym_files
                    market_bytes += sym_bytes
                    if sym_dir.name.upper() not in keep_set:
                        orphaned_symbols.append(sym_dir.name.upper())
                        orphaned_files += sym_files
                        orphaned_bytes += sym_bytes

    return {
        "total_files": total_files,
        "total_bytes": total_bytes,
        "market_files": market_files,
        "market_bytes": market_bytes,
        "orphaned_symbols": orphaned_symbols,
        "orphaned_files": orphaned_files,
        "orphaned_bytes": orphaned_bytes,
    }


def cleanup_orphaned_cache(
    cache_dir: str = DEFAULT_CACHE_DIR,
    market: str = "futures",
    keep_symbols: Sequence[str] = (),
) -> Dict[str, int]:
    """Delete cached symbol directories under data/<market>/ not present in keep_symbols."""
    mkt_dir = Path(cache_dir) / market.strip().lower()
    if not mkt_dir.is_dir():
        return {"removed_symbols": 0, "removed_files": 0, "freed_bytes": 0}

    keep_set = {normalize_symbol(s) for s in keep_symbols}
    removed_symbols = 0
    removed_files = 0
    freed_bytes = 0

    for sym_dir in list(mkt_dir.iterdir()):
        if not sym_dir.is_dir():
            continue
        if sym_dir.name.upper() in keep_set:
            continue
        for dp, _, fns in os.walk(sym_dir):
            for fn in fns:
                fp = Path(dp) / fn
                try:
                    freed_bytes += fp.stat().st_size
                except OSError:
                    pass
                removed_files += 1
        shutil.rmtree(sym_dir, ignore_errors=True)
        removed_symbols += 1

    return {
        "removed_symbols": removed_symbols,
        "removed_files": removed_files,
        "freed_bytes": freed_bytes,
    }


def repair_watchlist_gaps(
    symbols: Sequence[str],
    intervals: Sequence[str] = DEFAULT_SYNC_INTERVALS,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    cache_limit: int = DEFAULT_CACHE_LIMIT,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Scan cached files for gaps and backfill them via REST."""
    scanned = 0
    gaps_found = 0
    healed_candles = 0
    repaired_files = 0

    for sym in symbols:
        for iv in intervals:
            cached = read_cached_ohlcv(sym, iv, market=market, cache_dir=cache_dir)
            if not cached or not cached.get("candles"):
                continue
            scanned += 1
            gaps = detect_candle_gaps(cached["candles"], iv)
            if not gaps:
                continue
            gaps_found += len(gaps)
            _, status = sync_ohlcv_to_cache(
                symbol=sym,
                interval=iv,
                market=market,
                cache_dir=cache_dir,
                cache_limit=cache_limit,
                timeout=timeout,
                proxy=proxy,
            )
            repaired_files += 1
            if "healed +" in status:
                try:
                    part = status.split("healed +", 1)[1].rstrip(")")
                    healed_candles += int(part)
                except ValueError:
                    pass

    return {
        "scanned_files": scanned,
        "gaps_found": gaps_found,
        "repaired_files": repaired_files,
        "healed_candles": healed_candles,
    }

