"""Low-level JSON cache file paths, atomic writes, reads, and result slicing."""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.config import DEFAULT_CACHE_DIR, normalize_interval, normalize_symbol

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


@contextmanager
def _candle_write_lock(path: Path) -> Iterator[None]:
    """Serialize read/merge/write transactions across cache writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(f".{path.name}.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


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
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
        return None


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
