"""Low-level JSON cache file paths, atomic writes, reads, and result slicing."""

from __future__ import annotations

import gzip
import json
import os
import stat as _stat
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from core.config import DEFAULT_CACHE_DIR, ms_to_iso, normalize_interval, normalize_symbol, parse_time_to_ms
from core.exchanges import exchange_for_market

_JSON_CACHE_MAX_ENTRIES = 32
_JSON_CACHE_LOCK = threading.Lock()
_JSON_CACHE: "OrderedDict[str, Tuple[Tuple[int, int, int], Dict[str, Any]]]" = OrderedDict()


def clear_json_cache() -> None:
    """Clear the in-memory parsed JSON LRU cache."""
    with _JSON_CACHE_LOCK:
        _JSON_CACHE.clear()

def _interval_dirname(interval: str) -> str:
    interval = normalize_interval(interval)
    # Binance distinguishes '1m' and '1M' by case, but some filesystems do not.
    return "1month" if interval == "1M" else interval


def _partition_dir_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return Path(cache_dir) / market.strip().lower() / normalize_symbol(symbol) / _interval_dirname(interval)


def _manifest_file_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return _partition_dir_path(cache_dir, market, symbol, interval) / "manifest.json"


def _current_chunk_key(interval: str, now_ms: Optional[int] = None) -> str:
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    return _chunk_key_for_ts(now_ms, interval)


def _active_chunk_file_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return _partition_dir_path(cache_dir, market, symbol, interval) / f"{_current_chunk_key(interval)}.json"


_SUB_HOUR_INTERVALS = frozenset({"1s", "1m", "3m", "5m", "15m", "30m"})


def _chunk_key_for_ts(ts_ms: int, interval: str) -> str:
    dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    iv = normalize_interval(interval)
    if iv in _SUB_HOUR_INTERVALS:
        return f"{dt.year:04d}-{dt.month:02d}"
    return f"{dt.year:04d}"


def _atomic_write_json_gz(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path = path.parent / tmp_name
    try:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with gzip.open(tmp_path, "wb", compresslevel=6) as fh:
            fh.write(raw)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _read_chunk_file(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        if path.name.endswith(".gz"):
            with gzip.open(path, "rb") as fh:
                data = json.loads(fh.read().decode("utf-8"))
        else:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("candles"), list):
            return data
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, EOFError):
        return None
    return None


def _rebuild_manifest_from_dir(part_dir: Path) -> Optional[Dict[str, Any]]:
    """Rebuild manifest.json from chunk files in `part_dir` if manifest is missing or corrupt."""
    if not part_dir.is_dir():
        return None
    chunk_files = sorted(
        p for p in part_dir.iterdir()
        if p.is_file()
        and (p.name.endswith(".json.gz") or (p.name.endswith(".json") and p.name != "manifest.json" and not p.name.startswith("live")))
    )
    if not chunk_files:
        return None

    chunks: List[Dict[str, Any]] = []
    sample_meta: Dict[str, Any] = {}
    last_candle: Optional[Dict[str, Any]] = None
    for cf in chunk_files:
        data = _read_chunk_file(cf)
        if not data or not data.get("candles"):
            continue
        candles = data["candles"]
        if not sample_meta and isinstance(data.get("meta"), dict):
            sample_meta = data["meta"]
        last_candle = candles[-1]
        chunks.append({
            "key": cf.name.split(".")[0],
            "file": cf.name,
            "count": len(candles),
            "start_ts": int(candles[0]["timestamp"]),
            "end_ts": int(candles[-1]["timestamp"]),
        })
    if not chunks:
        return None
    chunks.sort(key=lambda c: int(c["start_ts"]))
    iv_dir_name = part_dir.name
    manifest: Dict[str, Any] = {
        "market": sample_meta.get("market") or part_dir.parent.parent.name.lower(),
        "symbol": sample_meta.get("symbol") or part_dir.parent.name.upper(),
        "interval": sample_meta.get("interval") or ("1M" if iv_dir_name == "1month" else iv_dir_name),
        "total_count": sum(int(c["count"]) for c in chunks),
        "earliest_ts": int(chunks[0]["start_ts"]),
        "latest_ts": int(chunks[-1]["end_ts"]),
        "end_utc": ms_to_iso(int(chunks[-1]["end_ts"])),
        "chunks": chunks,
    }
    if last_candle is not None:
        manifest["latest_close"] = last_candle.get("close")
        manifest["latest_candle_closed"] = last_candle.get("is_closed")
    try:
        _atomic_write_json(part_dir / "manifest.json", manifest)
    except OSError:
        pass
    return manifest


def _read_manifest_file(path: Path) -> Optional[Dict[str, Any]]:
    if path.is_file():
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("chunks"), list):
                return data
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return _rebuild_manifest_from_dir(path.parent)
    if path.parent.is_dir():
        return _rebuild_manifest_from_dir(path.parent)
    return None


def _cache_file_path(cache_dir: str, market: str, symbol: str, interval: str) -> Path:
    return _active_chunk_file_path(cache_dir, market, symbol, interval)


def _ratio_cache_file_path(
    cache_dir: str,
    market: str,
    numerator: str,
    denominator: str,
    interval: str,
) -> Path:
    den = normalize_symbol(denominator)
    filename = "live-btcpair.json" if den == "BTCUSDT" else f"live-vs_{den}.json"
    return _partition_dir_path(cache_dir, market, numerator, interval) / filename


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
    os.replace(staged, path)
    with _JSON_CACHE_LOCK:
        _JSON_CACHE.pop(os.fspath(path), None)
    if path.name != "manifest.json" and path.suffix == ".json" and not path.name.startswith("live"):
        manifest_path = path.with_name("manifest.json")
        _refresh_manifest_from_active_chunk(manifest_path, path)


def _refresh_manifest_from_active_chunk(manifest_path: Path, chunk_path: Path) -> None:
    manifest = _read_manifest_file(manifest_path)
    chunk_meta = _read_cache_meta_file(chunk_path)
    if not chunk_meta:
        return
    if manifest is None:
        manifest = {
            "market": chunk_meta.get("market"),
            "symbol": chunk_meta.get("symbol"),
            "interval": chunk_meta.get("interval"),
            "total_count": 0,
            "earliest_ts": None,
            "latest_ts": None,
            "chunks": [],
        }
    key = chunk_path.stem
    chunks_by_key: Dict[str, Dict[str, Any]] = {
        c["key"]: c for c in (manifest.get("chunks") or []) if "key" in c
    }
    start_ts = chunk_meta.get("start_ts") or parse_time_to_ms(chunk_meta.get("start_utc"))
    end_ts = chunk_meta.get("end_ts") or parse_time_to_ms(chunk_meta.get("end_utc"))
    count = int(chunk_meta.get("count", 0))
    if count > 0 and start_ts is not None and end_ts is not None:
        chunks_by_key[key] = {
            "key": key,
            "file": chunk_path.name,
            "count": count,
            "start_ts": int(start_ts),
            "end_ts": int(end_ts),
        }
    sorted_chunks = sorted(chunks_by_key.values(), key=lambda c: int(c["start_ts"]))
    manifest["chunks"] = sorted_chunks
    manifest["total_count"] = sum(int(c.get("count", 0)) for c in sorted_chunks)
    if sorted_chunks:
        manifest["earliest_ts"] = int(sorted_chunks[0]["start_ts"])
        manifest["latest_ts"] = int(sorted_chunks[-1]["end_ts"])
    if chunk_meta.get("end_utc"):
        manifest["end_utc"] = chunk_meta["end_utc"]
    if "latest_close" in chunk_meta:
        manifest["latest_close"] = chunk_meta["latest_close"]
    if "latest_candle_closed" in chunk_meta:
        manifest["latest_candle_closed"] = chunk_meta["latest_candle_closed"]
    if "fetched_at_ms" in chunk_meta:
        manifest["fetched_at_ms"] = chunk_meta["fetched_at_ms"]
        manifest["fetched_at_utc"] = chunk_meta.get("fetched_at_utc")
    _atomic_write_json(manifest_path, manifest)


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


def read_cached_meta(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Read only cached metadata for (market, symbol, interval) without parsing all candles."""
    manifest_path = _manifest_file_path(cache_dir, market, symbol, interval)
    manifest = _read_manifest_file(manifest_path)
    if manifest:
        mkt = market.strip().lower()
        merged = {
            "exchange": exchange_for_market(mkt),
            "market": mkt,
            "symbol": normalize_symbol(symbol),
            "interval": normalize_interval(interval),
            "count": int(manifest.get("total_count", 0)),
            "partitioned": True,
            "chunks_count": len(manifest.get("chunks") or []),
        }
        if manifest.get("earliest_ts") is not None:
            merged["start_utc"] = ms_to_iso(int(manifest["earliest_ts"]))
        for k in ("end_utc", "latest_close", "latest_candle_closed", "fetched_at_ms", "fetched_at_utc"):
            if k in manifest:
                merged[k] = manifest[k]
        return merged
    active_path = _active_chunk_file_path(cache_dir, market, symbol, interval)
    return _read_cache_meta_file(active_path)


def read_cached_ratio_meta(
    numerator: str,
    denominator: str = "BTCUSDT",
    interval: str = "1h",
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Read only cached metadata for a synthetic ratio file without parsing all candles."""
    path = _ratio_cache_file_path(cache_dir, market, numerator, denominator, interval)
    return _read_cache_meta_file(path)


def read_cached_ohlcv(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
    limit: Optional[int] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Read cached OHLCV JSON from period chunks for (market, symbol, interval)."""
    active_path = _active_chunk_file_path(cache_dir, market, symbol, interval)
    if start_time is None and end_time is None and limit is not None and limit > 0:
        active_only = _read_cache_json_file(active_path, limit=limit)
        if active_only is not None and len(active_only["candles"]) >= limit:
            return active_only

    manifest_path = _manifest_file_path(cache_dir, market, symbol, interval)
    manifest = _read_manifest_file(manifest_path)
    if manifest is not None:
        return _read_partitioned_ohlcv(
            cache_dir, market, symbol, interval, manifest,
            limit=limit, start_time=start_time, end_time=end_time,
        )

    data = _read_cache_json_file(active_path, limit=None if (start_time or end_time) else limit)
    if data and (start_time is not None or end_time is not None):
        start_ms = parse_time_to_ms(start_time)
        end_ms = parse_time_to_ms(end_time)
        filtered = [
            c for c in data["candles"]
            if (start_ms is None or int(c["timestamp"]) >= start_ms)
            and (end_ms is None or int(c["timestamp"]) <= end_ms)
        ]
        if limit is not None and limit > 0 and len(filtered) > limit:
            filtered = filtered[:limit] if start_ms is not None else filtered[-limit:]
        return _result_with_candles(data, filtered)
    return data


def _read_partitioned_ohlcv(
    cache_dir: str,
    market: str,
    symbol: str,
    interval: str,
    manifest: Dict[str, Any],
    limit: Optional[int] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    part_dir = _partition_dir_path(cache_dir, market, symbol, interval)
    start_ms = parse_time_to_ms(start_time)
    end_ms = parse_time_to_ms(end_time)

    chunks = sorted(manifest.get("chunks") or [], key=lambda c: int(c["start_ts"]))
    selected_chunks: List[Dict[str, Any]] = []
    if start_ms is not None or end_ms is not None:
        for ch in chunks:
            c_start = int(ch["start_ts"])
            c_end = int(ch["end_ts"])
            if start_ms is not None and c_end < start_ms:
                continue
            if end_ms is not None and c_start > end_ms:
                continue
            selected_chunks.append(ch)
    elif limit is not None and limit > 0:
        acc = 0
        for ch in reversed(chunks):
            selected_chunks.append(ch)
            acc += int(ch.get("count", 0))
            if acc >= limit:
                break
        selected_chunks.reverse()
    else:
        selected_chunks = chunks

    merged_by_ts: Dict[int, Dict[str, Any]] = {}
    last_chunk_meta: Optional[Dict[str, Any]] = None
    for ch in selected_chunks:
        ch_path = part_dir / ch["file"]
        ch_data = _read_cache_json_file(ch_path) if ch["file"].endswith(".json") else _read_chunk_file(ch_path)
        if not ch_data:
            continue
        last_chunk_meta = ch_data.get("meta")
        for c in ch_data["candles"]:
            ts = int(c["timestamp"])
            if start_ms is not None and ts < start_ms:
                continue
            if end_ms is not None and ts > end_ms:
                continue
            merged_by_ts[ts] = c

    ordered = [merged_by_ts[ts] for ts in sorted(merged_by_ts)]
    if limit is not None and limit > 0 and len(ordered) > limit:
        ordered = ordered[:limit] if start_ms is not None else ordered[-limit:]

    mkt = market.strip().lower()
    base_meta = dict(last_chunk_meta) if last_chunk_meta else {
        "exchange": exchange_for_market(mkt),
        "market": mkt,
        "endpoint": manifest.get("endpoint", "cache"),
        "symbol": normalize_symbol(symbol),
        "interval": normalize_interval(interval),
        "fetched_at_utc": manifest.get("fetched_at_utc"),
        "fetched_at_ms": manifest.get("fetched_at_ms", 0),
    }
    if manifest.get("fetched_at_utc"):
        base_meta["fetched_at_utc"] = manifest["fetched_at_utc"]
    if manifest.get("fetched_at_ms"):
        base_meta["fetched_at_ms"] = manifest["fetched_at_ms"]
    return _result_with_candles({"meta": base_meta, "candles": []}, ordered)


def write_historical_chunks(
    symbol: str,
    interval: str,
    market: str,
    cache_dir: str,
    candles: List[Dict[str, Any]],
    compress: bool = True,
    hot_limit: int = 500,
) -> Dict[str, Any]:
    """
    Persist candles into the time-partitioned directory layout (manifest.json + period chunks).
    Active current period is stored as plain .json; closed past periods as .json.gz (when compress=True).
    """
    norm_sym = normalize_symbol(symbol)
    norm_iv = normalize_interval(interval)
    mkt = market.strip().lower()
    part_dir = _partition_dir_path(cache_dir, mkt, norm_sym, norm_iv)
    manifest_path = _manifest_file_path(cache_dir, mkt, norm_sym, norm_iv)
    current_key = _current_chunk_key(norm_iv)

    with _candle_write_lock(manifest_path):
        part_dir.mkdir(parents=True, exist_ok=True)
        manifest = _read_manifest_file(manifest_path) or {
            "market": mkt,
            "symbol": norm_sym,
            "interval": norm_iv,
            "total_count": 0,
            "earliest_ts": None,
            "latest_ts": None,
            "chunks": [],
        }

        # Keep only closed candles on disk; forming open candles live in RAM only.
        closed_candles = [c for c in candles if c.get("is_closed", True)]
        if not closed_candles:
            _atomic_write_json(manifest_path, manifest)
            return manifest

        grouped: Dict[str, Dict[int, Dict[str, Any]]] = {}
        for c in closed_candles:
            ts = int(c["timestamp"])
            key = _chunk_key_for_ts(ts, norm_iv)
            grouped.setdefault(key, {})[ts] = c

        chunks_by_key: Dict[str, Dict[str, Any]] = {
            c["key"]: c for c in (manifest.get("chunks") or []) if "key" in c
        }
        now_ms = int(time.time() * 1000)

        # Auto-compress any past closed period chunks that are still plain .json (month/year rollover)
        if compress:
            for key, ch_entry in list(chunks_by_key.items()):
                if key != current_key and ch_entry.get("file", "").endswith(".json") and key not in grouped:
                    plain_path = part_dir / ch_entry["file"]
                    if plain_path.is_file():
                        old_data = _read_chunk_file(plain_path)
                        if old_data and old_data.get("candles"):
                            gz_name = f"{key}.json.gz"
                            _atomic_write_json_gz(part_dir / gz_name, old_data)
                            plain_path.unlink(missing_ok=True)
                            ch_entry["file"] = gz_name

        for key, new_map in grouped.items():
            existing_entry = chunks_by_key.get(key)
            existing_file = part_dir / existing_entry["file"] if existing_entry else None
            if existing_file and existing_file.is_file():
                old_chunk = _read_chunk_file(existing_file)
                if old_chunk:
                    for c in old_chunk["candles"]:
                        ts = int(c["timestamp"])
                        if ts not in new_map:
                            new_map[ts] = c
            sorted_chunk_candles = [new_map[ts] for ts in sorted(new_map.keys())]
            use_gz = compress and (key != current_key)
            ext = ".json.gz" if use_gz else ".json"
            filename = f"{key}{ext}"
            out_path = part_dir / filename
            chunk_meta = {
                "exchange": exchange_for_market(mkt),
                "symbol": norm_sym,
                "interval": norm_iv,
                "market": mkt,
                "chunk_key": key,
                "fetched_at_utc": ms_to_iso(now_ms),
                "fetched_at_ms": now_ms,
                "start_ts": sorted_chunk_candles[0]["timestamp"],
                "end_ts": sorted_chunk_candles[-1]["timestamp"],
            }
            chunk_payload = _result_with_candles({"meta": chunk_meta, "candles": []}, sorted_chunk_candles)
            if use_gz:
                _atomic_write_json_gz(out_path, chunk_payload)
            else:
                with _stage_json_write(out_path, chunk_payload) as tmp_path:
                    os.replace(tmp_path, out_path)
                    with _JSON_CACHE_LOCK:
                        _JSON_CACHE.pop(os.fspath(out_path), None)
            alt_path = part_dir / f"{key}{'.json' if use_gz else '.json.gz'}"
            if alt_path.is_file() and alt_path != out_path:
                alt_path.unlink(missing_ok=True)
            chunks_by_key[key] = {
                "key": key,
                "file": filename,
                "count": len(sorted_chunk_candles),
                "start_ts": sorted_chunk_candles[0]["timestamp"],
                "end_ts": sorted_chunk_candles[-1]["timestamp"],
            }

        sorted_chunks = sorted(chunks_by_key.values(), key=lambda c: int(c["start_ts"]))
        manifest["chunks"] = sorted_chunks
        manifest["total_count"] = sum(int(c["count"]) for c in sorted_chunks)
        manifest["earliest_ts"] = int(sorted_chunks[0]["start_ts"])
        manifest["latest_ts"] = int(sorted_chunks[-1]["end_ts"])
        manifest["end_utc"] = ms_to_iso(int(sorted_chunks[-1]["end_ts"]))
        latest_candle = max(closed_candles, key=lambda c: int(c["timestamp"]))
        manifest["latest_close"] = latest_candle["close"]
        manifest["latest_candle_closed"] = latest_candle.get("is_closed")
        manifest["fetched_at_ms"] = now_ms
        manifest["fetched_at_utc"] = ms_to_iso(now_ms)
        _atomic_write_json(manifest_path, manifest)
        return manifest


def append_closed_candles_to_chunk(
    symbol: str,
    interval: str,
    market: str,
    cache_dir: str,
    candles: List[Dict[str, Any]],
    compress: bool = True,
) -> Dict[str, Any]:
    """Persist newly closed candles into their period chunk(s) and update manifest.json."""
    return write_historical_chunks(
        symbol=symbol,
        interval=interval,
        market=market,
        cache_dir=cache_dir,
        candles=candles,
        compress=compress,
    )


def get_series_history_info(
    symbol: str,
    interval: str,
    market: str = "futures",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Return earliest/latest timestamps, count, and backfill state for a cached series."""
    meta = read_cached_meta(symbol, interval, market=market, cache_dir=cache_dir)
    if not meta:
        return None
    start_ts = parse_time_to_ms(meta.get("start_utc"))
    end_ts = parse_time_to_ms(meta.get("end_utc"))
    return {
        "count": int(meta.get("count") or 0),
        "start_utc": meta.get("start_utc"),
        "end_utc": meta.get("end_utc"),
        "start_ts": start_ts,
        "end_ts": end_ts,
        "partitioned": bool(meta.get("partitioned", False)),
        "chunks_count": int(meta.get("chunks_count", 0)),
    }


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
