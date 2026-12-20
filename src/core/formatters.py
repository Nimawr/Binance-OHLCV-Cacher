"""Output formatters (compact MCP/API payload and watch summary line)."""

from __future__ import annotations

from typing import Any, Dict, List


def compact_ohlcv_payload(result: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an OHLCV cache result into a token-efficient [t, o, h, l, c, v] array structure."""
    return {
        "meta": result.get("meta", {}),
        "columns": ["t", "o", "h", "l", "c", "v"],
        "candles": [
            [
                c.get("timestamp", c.get("open_time")),
                c["open"],
                c["high"],
                c["low"],
                c["close"],
                c["volume"],
            ]
            for c in result.get("candles", [])
        ],
    }


def _format_watch_line(summary: Dict[str, Any]) -> str:
    ts = summary["synced_at_utc"]
    parts: List[str] = []
    for sym in summary["symbols"]:
        tf_map = summary["results"].get(sym, {})
        # Pick 15m or first available interval for price display
        sample = tf_map.get("15m") or next(iter(tf_map.values()), None)
        price = sample["latest_close"] if sample else "ERR"
        updated_tfs = [
            f"{iv}:{info['status']}"
            for iv, info in tf_map.items()
            if "updated(+0)" not in info["status"]
        ]
        detail = f" [{', '.join(updated_tfs)}]" if updated_tfs else ""
        parts.append(f"{sym}={price}{detail}")
    err_txt = f" | errors={len(summary['errors'])}" if summary["errors"] else ""
    return f"[{ts}] ({summary['market']}) " + " | ".join(parts) + err_txt

