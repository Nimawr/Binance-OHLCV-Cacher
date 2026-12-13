"""Low-level JSON cache file paths, atomic writes, reads, and result slicing."""

from __future__ import annotations

import json
import os
import stat as _stat
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol

_JSON_CACHE_MAX_ENTRIES = 32
_JSON_CACHE_LOCK = threading.Lock()
_JSON_CACHE: "OrderedDict[str, Tuple[Tuple[int, int, int], Dict[str, Any]]]" = OrderedDict()

def _interval_filename(interval: str) -> str:
    interval = normalize_interval(interval)
    # Binance distinguishes these intervals by case, but some filesystems do not.
    return "1month.json" if interval == "1M" else f"{interval}.json"


def _interval_cache_candidates(path: Path, interval: str) -> Tuple[Path, ...]:
    if interval == "1m":
        return path, path.with_name("1minute.json")
    if interval == "1M":
        return path, path.with_name("1M.json")
    return (path,)


def _cache_file_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return Path(cache_dir) / market.strip().lower() / normalize_symbol(symbol) / _interval_filename(interval)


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
        / _interval_filename(interval)
    )


@contextmanager
def _stage_json_write(path: Path, payload: Dict[str, Any]) -> Iterator[Path]:
    """Serialize beside the destination so the caller can publish with an atomic replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path = path.parent / tmp_name
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        yield tmp_path
    finally:
        tmp_path.unlink(missing_ok=True)


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    with _stage_json_write(path, payload) as tmp_path:
        _publish_staged_json(tmp_path, path)


_THREAD_HELD_LOCKS = threading.local()


@contextmanager
def _candle_write_lock(path: Path, timeout_sec: float = 60.0) -> Iterator[None]:
    """Serialize read/merge/write transactions across cache writers (reentrant per thread)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    held: Dict[str, int] = getattr(_THREAD_HELD_LOCKS, "counts", None)  # type: ignore[assignment]
    if held is None:
        held = {}
        _THREAD_HELD_LOCKS.counts = held
    key = str(lock_path.resolve())
    if held.get(key, 0) > 0:
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return

    with lock_path.open("a+b") as lock:
        fd = lock.fileno()
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout_sec
            while True:
                try:
                    lock.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            held[key] = 1
            try:
                yield
            finally:
                held.pop(key, None)
                try:
                    lock.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            held[key] = 1
            try:
                yield
            finally:
                held.pop(key, None)
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass


def _publish_staged_json(staged: Path, path: Path) -> None:
    if path.name == "1m.json":
        # On a case-insensitive volume, a legacy monthly file can occupy the
        # minute filename. Preserve it before the first minute write replaces it.
        monthly_path = path.with_name("1month.json")
        if not monthly_path.exists() and _recorded_interval(path) == "1M":
            try:
                os.link(path, monthly_path)
            except (FileExistsError, FileNotFoundError):
                pass
    os.replace(staged, path)
    with _JSON_CACHE_LOCK:
        _JSON_CACHE.pop(os.fspath(path), None)


def _recorded_interval(path: Path) -> Optional[str]:
    try:
        with path.open(encoding="utf-8") as fh:
            prefix = fh.read(4096)
        # The usual cache format stores compact metadata before the candles.
        if prefix.startswith('{"meta":'):
            meta, _ = json.JSONDecoder().raw_decode(prefix, len('{"meta":'))
            if isinstance(meta, dict):
                return meta.get("interval")
    except OSError:
        return None
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    data = _read_cache_json_file(path)
    return data["meta"].get("interval") if data and isinstance(data["meta"], dict) else None


def _slice_result(result: Dict[str, Any], limit: int) -> Dict[str, Any]:
    candles = result["candles"]
    if limit <= 0 or len(candles) <= limit:
        return result
    return _result_with_candles(result, candles[-limit:])


def _result_with_candles(result: Dict[str, Any], candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Keep cache metadata and recompute statistics for the selected candles."""
    meta = dict(result["meta"])
    meta["count"] = len(candles)
    if candles:
        first_open = candles[0]["open"]
        last_close = candles[-1]["close"]
        pct_change = ((last_close - first_open) / first_open * 100.0) if first_open else 0.0
        meta.update(
            {
                "start_utc": candles[0].get("datetime_utc") or candles[0].get("open_time_utc"),
                "end_utc": candles[-1].get("datetime_utc") or candles[-1].get("open_time_utc"),
                "latest_close": last_close,
                "latest_candle_closed": candles[-1].get("is_closed"),
                "period_high": max(c["high"] for c in candles),
                "period_low": min(c["low"] for c in candles),
                "period_change_pct": round(pct_change, 4),
            }
        )
    else:
        for key in (
            "start_utc", "end_utc", "latest_close", "latest_candle_closed", "period_high", "period_low",
            "period_change_pct",
        ):
            meta.pop(key, None)
    return {"meta": meta, "candles": candles}


def _clone_cache_result(data: Dict[str, Any], limit: Optional[int] = None) -> Dict[str, Any]:
    candles = data["candles"]
    if limit is not None and limit > 0 and len(candles) > limit:
        sliced = [dict(c) for c in candles[-limit:]]
        return _result_with_candles(data, sliced)
    return {
        "meta": dict(data["meta"]),
        "candles": [dict(c) for c in candles],
    }


def _read_cache_json_file(path: Path, limit: Optional[int] = None) -> Optional[Dict[str, Any]]:
    key = os.fspath(path)
    try:
        st = path.stat()
    except OSError:
        with _JSON_CACHE_LOCK:
            _JSON_CACHE.pop(key, None)
        return None
    if not _stat.S_ISREG(st.st_mode):
        return None
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)

    with _JSON_CACHE_LOCK:
        cached = _JSON_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _JSON_CACHE.move_to_end(key)
            return _clone_cache_result(cached[1], limit=limit)

    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or "candles" not in data or "meta" not in data:
            return None
        if not isinstance(data["meta"], dict) or not isinstance(data["candles"], list):
            return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
        return None

    with _JSON_CACHE_LOCK:
        _JSON_CACHE[key] = (stamp, data)
        _JSON_CACHE.move_to_end(key)
        while len(_JSON_CACHE) > _JSON_CACHE_MAX_ENTRIES:
            _JSON_CACHE.popitem(last=False)
    return _clone_cache_result(data, limit=limit)


def _read_interval_cache(path: Path, interval: str, limit: Optional[int]) -> Optional[Dict[str, Any]]:
    interval = normalize_interval(interval)
    candidates = _interval_cache_candidates(path, interval)
    if interval == "1m":
        canonical, transitional = candidates
        try:
            if transitional.stat().st_mtime_ns > canonical.stat().st_mtime_ns:
                candidates = transitional, canonical
        except OSError:
            pass
    for candidate in candidates:
        data = _read_cache_json_file(candidate, limit=limit)
        if not data or not isinstance(data["meta"], dict):
            continue
        recorded_interval = data["meta"].get("interval")
        if recorded_interval == interval or (recorded_interval is None and interval not in ("1m", "1M")):
            return data
        # Older cache files without interval metadata are only identifiable by
        # their actual directory entry, not by a case-insensitive path lookup.
        if recorded_interval is None:
            try:
                if any(entry.name == candidate.name for entry in candidate.parent.iterdir()):
                    return data
            except OSError:
                continue
    return None


def _read_cache_meta_file(path: Path) -> Optional[Dict[str, Any]]:
    """Read only the leading `meta` object (first 4 KB) without parsing the candles array."""
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            prefix = fh.read(4096)
        if prefix.startswith('{"meta":'):
            meta, _ = json.JSONDecoder().raw_decode(prefix, len('{"meta":'))
            if isinstance(meta, dict) and isinstance(meta.get("count"), int) and (
                meta["count"] == 0 or ("latest_close" in meta and "end_utc" in meta)
            ):
                return meta
    except OSError:
        return None
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        pass
    data = _read_cache_json_file(path)
    if not data or not isinstance(data.get("meta"), dict):
        return None
    candles = data.get("candles") or []
    meta = dict(data["meta"])
    meta.setdefault("count", len(candles))
    if candles:
        last = candles[-1]
        meta.setdefault("latest_close", last.get("close"))
        meta.setdefault("end_utc", last.get("datetime_utc") or last.get("open_time_utc"))
    return meta


def _read_interval_meta(path: Path, interval: str) -> Optional[Dict[str, Any]]:
    interval = normalize_interval(interval)
    candidates = _interval_cache_candidates(path, interval)
    if interval == "1m":
        canonical, transitional = candidates
        try:
            if transitional.stat().st_mtime_ns > canonical.stat().st_mtime_ns:
                candidates = transitional, canonical
        except OSError:
            pass
    for candidate in candidates:
        meta = _read_cache_meta_file(candidate)
        if not meta:
            continue
        recorded_interval = meta.get("interval")
        if recorded_interval == interval or (recorded_interval is None and interval not in ("1m", "1M")):
            return meta
        if recorded_interval is None:
            try:
                if any(entry.name == candidate.name for entry in candidate.parent.iterdir()):
                    return meta
            except OSError:
                continue
    return None


def read_cached_meta(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Read only cached metadata for (market, symbol, interval) without parsing all candles."""
    path = _cache_file_path(cache_dir, market, symbol, interval)
    return _read_interval_meta(path, interval)


def read_cached_ratio_meta(
    numerator: str,
    denominator: str = "BTCUSDT",
    interval: str = "1h",
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Read only cached metadata for a synthetic ratio file without parsing all candles."""
    path = _ratio_cache_file_path(cache_dir, market, numerator, denominator, interval)
    return _read_interval_meta(path, interval)


def read_cached_ohlcv(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    limit: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Read cached OHLCV JSON for (market, symbol, interval) if present and valid."""
    path = _cache_file_path(cache_dir, market, symbol, interval)
    return _read_interval_cache(path, interval, limit)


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
    return _read_interval_cache(path, interval, limit)
