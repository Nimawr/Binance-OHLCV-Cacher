"""Binance public data.binance.vision monthly kline archive fetcher (zero API weight)."""

from __future__ import annotations

import csv
import io
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.config import normalize_interval, normalize_symbol
from network.proxy import resolve_http_proxy
from network.rest import rows_to_candles

_ARCHIVE_BASE = "https://data.binance.vision/data"


def _archive_monthly_url(market: str, symbol: str, interval: str, year: int, month: int) -> str:
    mkt = market.strip().lower()
    sym = normalize_symbol(symbol)
    iv = normalize_interval(interval)
    prefix = "futures/um" if mkt == "futures" else "spot"
    return f"{_ARCHIVE_BASE}/{prefix}/monthly/klines/{sym}/{iv}/{sym}-{iv}-{year:04d}-{month:02d}.zip"


def _normalize_archive_ts(raw_val: str) -> int:
    ts = int(raw_val)
    # Binance Spot archives from 2025+ may use microseconds (16 digits) instead of milliseconds (13 digits).
    if ts > 10**14:
        return ts // 1000
    return ts


def fetch_archive_month(
    symbol: str,
    interval: str,
    year: int,
    month: int,
    market: str = "futures",
    timeout: int = 20,
    proxy: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """
    Download and parse one monthly kline ZIP from data.binance.vision.
    Returns normalized candle dicts sorted by timestamp, or None if unavailable (404/network).
    """
    now = datetime.now(timezone.utc)
    if (year, month) >= (now.year, now.month):
        # Current or future month does not have a finalized monthly archive yet.
        return None

    url = _archive_monthly_url(market, symbol, interval, year, month)
    effective_proxy = resolve_http_proxy(proxy)
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({"http": effective_proxy, "https": effective_proxy}))
        if effective_proxy
        else urllib.request.build_opener()
    )
    req = urllib.request.Request(url, headers={"User-Agent": "ai-agent-binance-ohlcv/2.0"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            payload = resp.read()
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        return None
    except (urllib.error.URLError, TimeoutError, OSError):
        return None

    raw_rows: List[List[Any]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
            if not csv_names:
                return None
            with zf.open(csv_names[0]) as fh:
                reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8"))
                for row in reader:
                    if not row:
                        continue
                    # Skip optional CSV header row (e.g. "open_time,open,...")
                    if not row[0].strip().lstrip("-").isdigit():
                        continue
                    if len(row) < 9:
                        continue
                    open_ms = _normalize_archive_ts(row[0].strip())
                    close_ms = _normalize_archive_ts(row[6].strip())
                    raw_rows.append([
                        open_ms,
                        row[1],
                        row[2],
                        row[3],
                        row[4],
                        row[5],
                        close_ms,
                        row[7],
                        row[8],
                    ])
    except (zipfile.BadZipFile, UnicodeDecodeError, ValueError):
        return None

    if not raw_rows:
        return None
    raw_rows.sort(key=lambda r: int(r[0]))
    return rows_to_candles(raw_rows, now_ms=int(time.time() * 1000))


def iter_months_backward(start_ms: int, end_ms: int) -> List[Tuple[int, int]]:
    """Return [(year, month), ...] covering [start_ms, end_ms] from newest to oldest."""
    start_dt = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc)
    end_dt = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc)
    cur_y, cur_m = end_dt.year, end_dt.month
    stop_y, stop_m = start_dt.year, start_dt.month
    months: List[Tuple[int, int]] = []
    while (cur_y, cur_m) >= (stop_y, stop_m):
        months.append((cur_y, cur_m))
        cur_m -= 1
        if cur_m == 0:
            cur_m = 12
            cur_y -= 1
    return months
