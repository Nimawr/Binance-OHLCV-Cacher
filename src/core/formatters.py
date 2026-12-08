"""Output formatters (JSON, compact, CSV, table, and watch summary line)."""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List

def _to_compact_dict(result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "meta": result["meta"],
        "columns": ["datetime_utc", "open", "high", "low", "close", "volume", "is_closed"],
        "rows": [
            [
                c["datetime_utc"],
                c["open"],
                c["high"],
                c["low"],
                c["close"],
                c["volume"],
                c["is_closed"],
            ]
            for c in result["candles"]
        ],
    }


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


def format_output(result: Dict[str, Any], fmt: str) -> str:
    meta = result["meta"]

    if meta.get("bundle"):
        if fmt == "json":
            return json.dumps(result, indent=2)
        if fmt == "compact":
            compact_bundle = {
                "meta": meta,
                "coin": _to_compact_dict(result["coin"]),
                "btc": _to_compact_dict(result["btc"]),
                "ratio": _to_compact_dict(result["ratio"]),
            }
            return json.dumps(compact_bundle, separators=(",", ":"))
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                ["symbol", "timestamp", "datetime_utc", "open", "high", "low", "close", "volume", "quote_volume", "trades", "is_closed"]
            )
            for key in ("coin", "btc", "ratio"):
                sub = result[key]
                sym = sub["meta"]["symbol"]
                for c in sub["candles"]:
                    writer.writerow(
                        [
                            sym,
                            c["timestamp"],
                            c["datetime_utc"],
                            c["open"],
                            c["high"],
                            c["low"],
                            c["close"],
                            c["volume"],
                            c.get("quote_volume", 0.0),
                            c.get("trades", 0),
                            c["is_closed"],
                        ]
                    )
            return buf.getvalue().rstrip("\r\n")
        if fmt == "table":
            return "\n\n".join(
                format_output(result[key], "table") for key in ("coin", "btc", "ratio")
            )
        raise ValueError(f"Unsupported format: {fmt}")

    candles = result["candles"]

    if fmt == "json":
        return json.dumps(result, indent=2)

    if fmt == "compact":
        return json.dumps(_to_compact_dict(result), separators=(",", ":"))

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            ["timestamp", "datetime_utc", "open", "high", "low", "close", "volume", "quote_volume", "trades", "is_closed"]
        )
        for c in candles:
            writer.writerow(
                [
                    c["timestamp"],
                    c["datetime_utc"],
                    c["open"],
                    c["high"],
                    c["low"],
                    c["close"],
                    c["volume"],
                    c.get("quote_volume", 0.0),
                    c.get("trades", 0),
                    c["is_closed"],
                ]
            )
        return buf.getvalue().rstrip("\r\n")

    if fmt == "table":
        header = (
            f"{meta['symbol']} | {meta['market'].upper()} | {meta['interval']} | "
            f"Candles: {meta['count']} | Last: {meta.get('latest_close', 'N/A')} "
            f"({meta.get('period_change_pct', 0):+.2f}%)"
        )
        cols = f"{'DATETIME (UTC)':<22} {'OPEN':>12} {'HIGH':>12} {'LOW':>12} {'CLOSE':>12} {'VOLUME':>14} {'CLOSED':>6}"
        sep = "-" * len(cols)
        lines = [header, sep, cols, sep]
        for c in candles:
            lines.append(
                f"{c['datetime_utc']:<22} "
                f"{c['open']:>12.6g} {c['high']:>12.6g} {c['low']:>12.6g} {c['close']:>12.6g} "
                f"{c['volume']:>14.4f} {str(c['is_closed']):>6}"
            )
        return "\n".join(lines)

    raise ValueError(f"Unsupported format: {fmt}")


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

