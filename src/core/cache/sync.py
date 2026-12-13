"""Incremental delta sync, watchlist sync, and smart ratio/bundle fetchers."""

from __future__ import annotations

import concurrent.futures
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.config import (
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_LIMIT,
    DEFAULT_SYNC_INTERVALS,
    _interval_to_ms,
    ms_to_iso,
    normalize_interval,
    normalize_symbol,
)
from network import rest as _rest
from network.rest import _build_meta, _compute_ratio_result
from .gaps import _backfill_gaps_for_candles, detect_candle_gaps
from .storage import (
    _atomic_write_json,
    _cache_file_path,
    _candle_write_lock,
    _ratio_cache_file_path,
    _slice_result,
    read_cached_ohlcv,
    read_cached_ratio_ohlcv,
)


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
    with _candle_write_lock(out_path):
        _atomic_write_json(out_path, ratio_res)
    return out_path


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
    result, status = _prepare_ohlcv_sync(
        existing, norm_symbol, norm_interval, market_key, cache_limit, max_age_sec, timeout, proxy,
    )
    if status != "fresh_cache":
        with _candle_write_lock(path):
            latest = read_cached_ohlcv(norm_symbol, norm_interval, market=market_key, cache_dir=cache_dir)
            if latest and latest != existing:
                baseline = {c["timestamp"]: c for c in (existing or {"candles": []})["candles"]}
                merged = {c["timestamp"]: c for c in result["candles"]}
                for candle in latest["candles"]:
                    ts = candle["timestamp"]
                    if candle != baseline.get(ts) and (candle.get("is_closed") or not merged.get(ts, {}).get("is_closed")):
                        merged[ts] = candle
                candles = [merged[ts] for ts in sorted(merged)]
                if cache_limit > 0:
                    candles = candles[-cache_limit:]
                result = _build_repaired_result(result, candles, norm_symbol, norm_interval, market_key)
            _atomic_write_json(path, result)
    return result, status


def _build_repaired_result(
    data: Dict[str, Any], candles: List[Dict[str, Any]], symbol: str, interval: str, market: str,
) -> Dict[str, Any]:
    meta = _build_meta(candles, market, data["meta"].get("endpoint", "cache"), symbol, interval, int(time.time() * 1000))
    return {"meta": {**data["meta"], **meta}, "candles": candles}


def repair_cached_ohlcv(
    data: Dict[str, Any], symbol: str, interval: str, market: str, cache_dir: str,
    timeout: int, proxy: Optional[str],
) -> Dict[str, Any]:
    """Fetch internal gaps and publish only candles still missing from the current cache."""
    cached = {int(c["timestamp"]): c for c in data["candles"]}
    repaired = cached.copy()
    if not _backfill_gaps_for_candles(repaired, symbol, interval, market, timeout=timeout, proxy=proxy):
        return data
    fetched = {ts: candle for ts, candle in repaired.items() if ts not in cached}
    path = _cache_file_path(cache_dir, market, symbol, interval)
    with _candle_write_lock(path):
        current = read_cached_ohlcv(symbol, interval, market=market, cache_dir=cache_dir)
        if not current or not current["candles"]:
            return data
        present = {int(c["timestamp"]): c for c in current["candles"]}
        first, last = min(present), max(present)
        additions = {ts: c for ts, c in fetched.items() if first < ts < last and ts not in present}
        if not additions:
            return current
        present.update(additions)
        candles = [present[ts] for ts in sorted(present)]
        updated = _build_repaired_result(current, candles, symbol, interval, market)
        # A historical repair does not make the newest candle any fresher.
        for key in ("fetched_at_ms", "fetched_at_utc"):
            if key in current["meta"]:
                updated["meta"][key] = current["meta"][key]
            else:
                updated["meta"].pop(key, None)
        _atomic_write_json(path, updated)
        return updated


def _prepare_ohlcv_sync(
    existing: Optional[Dict[str, Any]],
    norm_symbol: str,
    norm_interval: str,
    market_key: str,
    cache_limit: int,
    max_age_sec: Optional[float] = None,
    timeout: int = 15,
    proxy: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Fetch and merge missing history without changing the input or writing to disk."""
    now_ms = int(time.time() * 1000)
    seed_limit = cache_limit if cache_limit > 0 else DEFAULT_CACHE_LIMIT
    min_fresh_len = min(cache_limit, 50) if cache_limit > 0 else 50
    existing_candles = existing["candles"] if existing else []

    if existing_candles:
        fetched_ms = existing["meta"].get("fetched_at_ms", 0)
        if max_age_sec is not None and len(existing_candles) >= min_fresh_len:
            if (now_ms - fetched_ms) <= max_age_sec * 1000 and not detect_candle_gaps(existing_candles, norm_interval):
                return existing, "fresh_cache"

    fetch_params = {
        "symbol": norm_symbol, "interval": norm_interval, "market": market_key,
        "timeout": timeout, "proxy": proxy,
    }
    seed_status = None
    if not existing_candles or (cache_limit > 0 and len(existing_candles) < cache_limit):
        delta = _rest.fetch_ohlcv(limit=seed_limit, **fetch_params)
        seed_status = "seeded"
    else:
        last_ts = int(existing_candles[-1]["timestamp"])
        page_limit = 1500 if market_key == "futures" else 1000
        delta_limit = page_limit
        if cache_limit <= 0:
            step_ms = 28 * 86_400_000 if norm_interval == "1M" else _interval_to_ms(norm_interval)
            delta_limit = max(page_limit, (now_ms - last_ts) // step_ms + 2)
        delta = _rest.fetch_ohlcv(limit=delta_limit, start_time=str(last_ts), **fetch_params)
        if cache_limit > 0 and len(delta["candles"]) >= page_limit:
            delta = _rest.fetch_ohlcv(limit=seed_limit, **fetch_params)
            seed_status = "reseeded"

    delta_candles = delta["candles"]
    merged_by_ts = {int(c["timestamp"]): c for c in existing_candles}
    new_count = 0
    for c in delta_candles:
        ts = int(c["timestamp"])
        if ts not in merged_by_ts:
            new_count += 1
        merged_by_ts[ts] = c

    if cache_limit > 0 and len(merged_by_ts) > cache_limit:
        merged_by_ts = {ts: merged_by_ts[ts] for ts in sorted(merged_by_ts)[-cache_limit:]}

    healed_count = _backfill_gaps_for_candles(
        merged_by_ts,
        symbol=norm_symbol,
        interval=norm_interval,
        market=market_key,
        timeout=timeout,
        proxy=proxy,
    )

    if existing and seed_status is None and not delta_candles and healed_count == 0:
        meta = {**existing["meta"], "fetched_at_utc": ms_to_iso(now_ms), "fetched_at_ms": now_ms}
        return {"meta": meta, "candles": existing_candles}, "updated(+0)"

    sorted_ts = sorted(merged_by_ts.keys())
    if cache_limit > 0 and len(sorted_ts) > cache_limit:
        sorted_ts = sorted_ts[-cache_limit:]
    merged_candles = [merged_by_ts[ts] for ts in sorted_ts]
    for index, candle in enumerate(merged_candles[:-1]):
        if not candle.get("is_closed"):
            merged_candles[index] = {**candle, "is_closed": True}

    used_endpoint = delta["meta"].get("endpoint") or (existing["meta"].get("endpoint", "") if existing else "")
    meta = _build_meta(merged_candles, market_key, used_endpoint, norm_symbol, norm_interval, now_ms)
    updated_result = {"meta": meta, "candles": merged_candles}
    status = f"{seed_status}({len(merged_candles)}" if seed_status else f"updated(+{new_count}"
    if healed_count:
        status += f", healed +{healed_count}"
    status += ")"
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
    Sync multiple symbols and timeframes into their per-market JSON cache files.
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
        return _rest.fetch_ohlcv(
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
