"""Cache disk usage statistics and orphaned directory cleanup."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from core.config import DEFAULT_CACHE_DIR, normalize_symbol

_NON_CACHE_JSON_FILES = frozenset({"state.json", "daemon_status.json", "watchlist_listener.json"})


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
                if not fname.endswith(".json") or fname in _NON_CACHE_JSON_FILES:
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
