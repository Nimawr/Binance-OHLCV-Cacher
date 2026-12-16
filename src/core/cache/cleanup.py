"""Cache disk usage statistics and orphaned directory cleanup."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import resource
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from core.config import DEFAULT_CACHE_DIR, ms_to_iso, normalize_symbol
from .storage import _atomic_write_json, _candle_write_lock, _read_manifest_file

_NON_CACHE_JSON_FILES = frozenset({"state.json", "daemon_status.json", "watchlist_listener.json"})


def _is_cache_data_file(fname: str) -> bool:
    if fname in _NON_CACHE_JSON_FILES or fname.startswith("."):
        return False
    return fname.endswith(".json") or fname.endswith(".json.gz")


def get_current_rss_bytes() -> int:
    """Return current resident set size (RSS) in bytes for the running process."""
    if sys.platform == "darwin":
        try:
            libc = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib")
            MACH_TASK_BASIC_INFO = 20

            class _MachTaskBasicInfo(ctypes.Structure):
                _fields_ = [
                    ("virtual_size", ctypes.c_uint64),
                    ("resident_size", ctypes.c_uint64),
                    ("resident_size_max", ctypes.c_uint64),
                    ("user_time", ctypes.c_uint64),
                    ("system_time", ctypes.c_uint64),
                    ("policy", ctypes.c_int32),
                    ("suspend_count", ctypes.c_int32),
                ]

            info = _MachTaskBasicInfo()
            count = ctypes.c_uint32(ctypes.sizeof(info) // ctypes.sizeof(ctypes.c_int32))
            if libc.task_info(libc.mach_task_self(), MACH_TASK_BASIC_INFO, ctypes.byref(info), ctypes.byref(count)) == 0:
                return int(info.resident_size)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/self/statm", "r", encoding="utf-8") as fh:
                rss_pages = int(fh.read().split()[1])
            return rss_pages * os.sysconf("SC_PAGE_SIZE")
        except Exception:
            pass
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return raw if sys.platform == "darwin" else raw * 1024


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
    live_bytes = 0
    active_bytes = 0
    archive_bytes = 0
    chunk_files = 0
    orphaned_symbols: List[str] = []
    orphaned_files = 0
    orphaned_bytes = 0

    if root.is_dir():
        for dirpath, _, filenames in os.walk(root):
            for fname in filenames:
                if not _is_cache_data_file(fname):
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
                            if not _is_cache_data_file(fn):
                                continue
                            fp = Path(dp) / fn
                            try:
                                sz = fp.stat().st_size
                            except OSError:
                                sz = 0
                            sym_files += 1
                            sym_bytes += sz
                            if fn.endswith(".json.gz"):
                                archive_bytes += sz
                                chunk_files += 1
                            elif fn != "manifest.json" and not fn.startswith("live"):
                                active_bytes += sz
                                live_bytes += sz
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
        "live_bytes": live_bytes,
        "active_bytes": active_bytes,
        "archive_bytes": archive_bytes,
        "chunk_files": chunk_files,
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


def prune_history_before(
    cache_dir: str = DEFAULT_CACHE_DIR,
    market: str = "futures",
    cutoff_ts: int = 0,
    symbols: Optional[Sequence[str]] = None,
) -> Dict[str, int]:
    """Delete historical chunk files whose end_ts < cutoff_ts and update manifest.json."""
    mkt_dir = Path(cache_dir) / market.strip().lower()
    if not mkt_dir.is_dir():
        return {"removed_chunks": 0, "freed_bytes": 0}

    target_syms = {normalize_symbol(s) for s in symbols} if symbols else None
    removed_chunks = 0
    freed_bytes = 0

    for sym_dir in sorted(mkt_dir.iterdir()):
        if not sym_dir.is_dir():
            continue
        if target_syms is not None and sym_dir.name.upper() not in target_syms:
            continue
        for iv_dir in sorted(sym_dir.iterdir()):
            if not iv_dir.is_dir():
                continue
            manifest_path = iv_dir / "manifest.json"
            if not manifest_path.is_file():
                continue
            with _candle_write_lock(manifest_path):
                manifest = _read_manifest_file(manifest_path)
                if not manifest:
                    continue
                kept_chunks = []
                changed = False
                for ch in manifest.get("chunks") or []:
                    if int(ch.get("end_ts", 0)) < cutoff_ts:
                        fp = iv_dir / ch["file"]
                        try:
                            freed_bytes += fp.stat().st_size
                        except OSError:
                            pass
                        fp.unlink(missing_ok=True)
                        removed_chunks += 1
                        changed = True
                    else:
                        kept_chunks.append(ch)
                if changed:
                    manifest["chunks"] = kept_chunks
                    live_count = int(manifest.get("live_count", 0))
                    chunk_count = sum(int(c.get("count", 0)) for c in kept_chunks)
                    manifest["total_count"] = chunk_count + live_count
                    if kept_chunks:
                        manifest["earliest_ts"] = min(int(c["start_ts"]) for c in kept_chunks)
                    _atomic_write_json(manifest_path, manifest)

    return {"removed_chunks": removed_chunks, "freed_bytes": freed_bytes}


def get_historical_inventory(
    cache_dir: str = DEFAULT_CACHE_DIR,
    market: str = "futures",
) -> List[Dict[str, Any]]:
    """Return a per-symbol summary of all timeframes that have archived historical chunks."""
    mkt_dir = Path(cache_dir) / market.strip().lower()
    if not mkt_dir.is_dir():
        return []

    inventory: List[Dict[str, Any]] = []
    for sym_dir in sorted(mkt_dir.iterdir()):
        if not sym_dir.is_dir():
            continue
        tf_rows: List[Dict[str, Any]] = []
        for iv_dir in sorted(sym_dir.iterdir()):
            if not iv_dir.is_dir():
                continue
            manifest_path = iv_dir / "manifest.json"
            manifest = _read_manifest_file(manifest_path)
            if not manifest:
                continue
            chunks = manifest.get("chunks") or []
            if not chunks:
                continue
            archive_bytes = 0
            for ch in chunks:
                try:
                    archive_bytes += (iv_dir / ch["file"]).stat().st_size
                except OSError:
                    pass
            earliest_ts = manifest.get("earliest_ts")
            latest_ts = manifest.get("latest_ts")
            tf_rows.append({
                "interval": manifest.get("interval") or ("1M" if iv_dir.name == "1month" else iv_dir.name),
                "total_count": int(manifest.get("total_count", 0)),
                "chunks_count": len(chunks),
                "archive_bytes": archive_bytes,
                "earliest_ts": int(earliest_ts) if earliest_ts is not None else None,
                "latest_ts": int(latest_ts) if latest_ts is not None else None,
                "start_utc": ms_to_iso(int(earliest_ts)) if earliest_ts is not None else None,
                "end_utc": manifest.get("end_utc") or (ms_to_iso(int(latest_ts)) if latest_ts is not None else None),
            })
        if tf_rows:
            earliest_all = min((r["earliest_ts"] for r in tf_rows if r["earliest_ts"] is not None), default=None)
            latest_all = max((r["latest_ts"] for r in tf_rows if r["latest_ts"] is not None), default=None)
            inventory.append({
                "symbol": sym_dir.name.upper(),
                "timeframes": tf_rows,
                "total_count": sum(r["total_count"] for r in tf_rows),
                "chunks_count": sum(r["chunks_count"] for r in tf_rows),
                "archive_bytes": sum(r["archive_bytes"] for r in tf_rows),
                "start_utc": ms_to_iso(earliest_all) if earliest_all is not None else None,
                "end_utc": ms_to_iso(latest_all) if latest_all is not None else None,
            })

    inventory.sort(key=lambda item: (0 if item["symbol"] == "BTCUSDT" else 1, item["symbol"]))
    return inventory
