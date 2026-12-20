"""Configuration constants, symbol/interval normalization, and time helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

APP_VERSION = "0.4.3"

# Official public endpoints (data-api.binance.vision avoids geo-blocking for Spot market data)
SPOT_ENDPOINTS = [
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
    "https://api-gcp.binance.com/api/v3/klines",
    "https://api1.binance.com/api/v3/klines",
    "https://api2.binance.com/api/v3/klines",
    "https://api3.binance.com/api/v3/klines",
    "https://api4.binance.com/api/v3/klines",
]
FUTURES_ENDPOINTS = [
    "https://fapi.binance.com/fapi/v1/klines",
    # Binance documents api1-api4 as alternate API hosts. Keep the Futures
    # path unchanged and try these when the primary hostname cannot resolve.
    "https://fapi1.binance.com/fapi/v1/klines",
    "https://fapi2.binance.com/fapi/v1/klines",
    "https://fapi3.binance.com/fapi/v1/klines",
    "https://fapi4.binance.com/fapi/v1/klines",
]
SPOT_WS_HOSTS: List[Tuple[str, int]] = [
    ("data-stream.binance.vision", 9443),
    ("stream.binance.com", 9443),
]
FUTURES_WS_HOSTS: List[Tuple[str, int]] = [
    ("fstream.binance.com", 443),
]

VALID_INTERVALS = {
    "1s", "1m", "3m", "5m", "15m", "30m",
    "1h", "2h", "4h", "6h", "8h", "12h",
    "1d", "3d", "1w", "1M",
}

DEFAULT_SYNC_INTERVALS = ("4h", "1h", "15m", "5m", "1m")
DEFAULT_CACHE_DIR = "data"
DEFAULT_CACHE_LIMIT = 300

COMMON_QUOTES = ("USDT", "USDC", "FDUSD", "BUSD", "USD", "BTC", "ETH", "BNB", "EUR", "TRY")
MACRO_SYMBOLS = frozenset({"BTC.D", "USDT.D", "ETH.D", "TOTAL", "TOTAL2", "TOTAL3", "OTHERS", "OTHERS.D"})


def is_macro_symbol(symbol: str) -> bool:
    """Return True if normalized symbol is a TradingView CRYPTOCAP macro index (e.g. BTC.D, ETH.D, TOTAL3)."""
    sym = symbol.strip().upper()
    if sym.startswith("CRYPTOCAP:"):
        sym = sym[len("CRYPTOCAP:"):]
    return sym in MACRO_SYMBOLS or sym.endswith(".D")


def _has_known_quote(symbol: str) -> bool:
    return any(symbol.endswith(q) and len(symbol) > len(q) for q in COMMON_QUOTES)


def _round_sig(value: float, sig: int = 8) -> float:
    """Round a float to `sig` significant digits (safe for both large prices and tiny ratios like 1e-10)."""
    if value == 0.0:
        return 0.0
    return float(f"{value:.{sig}g}")


def split_exchange_symbol(raw_symbol: str) -> Tuple[Optional[str], str]:
    """Split an optional 'EXCHANGE:SYMBOL' prefix into `(exchange_lower_or_none, raw_sym)`.

    Examples:
        'CRYPTOCAP:TOTALES' -> ('cryptocap', 'TOTALES')
        'BINANCE:SOLUSDT'   -> ('binance', 'SOLUSDT')
        'SOL'               -> (None, 'SOL')
    """
    text = raw_symbol.strip().upper().replace("/", "").replace("-", "").replace("_", "")
    if ":" in text:
        prefix, rest = text.split(":", 1)
        ex = prefix.strip().lower()
        sym = rest.strip()
        if not sym:
            raise ValueError("Symbol cannot be empty.")
        return ex, sym
    if not text:
        raise ValueError("Symbol cannot be empty.")
    return None, text


def normalize_symbol(raw_symbol: str) -> str:
    """Normalize inputs like 'btc/usdt', 'SOL-USDT', 'SOL', or 'CRYPTOCAP:TOTALES'."""
    explicit_ex, symbol = split_exchange_symbol(raw_symbol)
    if explicit_ex == "cryptocap":
        return symbol
    if explicit_ex == "binance":
        return symbol if _has_known_quote(symbol) else f"{symbol}USDT"
    if is_macro_symbol(symbol):
        return symbol
    if not _has_known_quote(symbol):
        symbol = f"{symbol}USDT"
    return symbol


def normalize_interval(raw_interval: str) -> str:
    """Normalize timeframe strings while preserving Binance's distinction between '1m' (minute) and '1M' (month)."""
    iv = raw_interval.strip()
    if iv in VALID_INTERVALS:
        return iv
    lower = iv.lower()
    if lower in VALID_INTERVALS:
        return lower
    raise ValueError(
        f"Invalid interval '{raw_interval}'. Valid intervals: {', '.join(sorted(VALID_INTERVALS))}"
    )


def parse_intervals_arg(raw_intervals: Optional[str]) -> Tuple[str, ...]:
    """Parse comma-separated timeframes (e.g., '4h,1h,15m,5m,1m') into normalized tuple."""
    if not raw_intervals:
        return DEFAULT_SYNC_INTERVALS
    items: List[str] = []
    for part in raw_intervals.replace(" ", ",").split(","):
        p = part.strip()
        if not p:
            continue
        iv = normalize_interval(p)
        if iv not in items:
            items.append(iv)
    if not items:
        return DEFAULT_SYNC_INTERVALS
    return tuple(items)


def parse_time_to_ms(value: Optional[str]) -> Optional[int]:
    """Parse an ISO-8601 date/datetime string or Unix timestamp (seconds or ms) into UTC milliseconds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    if text.isdigit():
        num = int(text)
        return num if num > 10**11 else num * 1000

    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso_text)
    except ValueError as exc:
        raise ValueError(
            f"Invalid time format '{value}'. Use ISO-8601 (e.g. '2026-01-15' or '2026-01-15T12:00:00Z') or Unix timestamp."
        ) from exc

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


_INTERVAL_MS_MAP: Dict[str, int] = {
    "1s": 1_000,
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "3d": 259_200_000,
    "1w": 604_800_000,
    "1M": 2_592_000_000,
}


def _interval_to_ms(iv: str) -> int:
    return _INTERVAL_MS_MAP.get(normalize_interval(iv), 60_000)


def ms_to_iso(ts_ms: int) -> str:
    """Convert UTC milliseconds to ISO-8601 string."""
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ms_to_local(ts_ms: int) -> str:
    """Convert UTC milliseconds to the system's local timezone display string."""
    return datetime.fromtimestamp(ts_ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def utc_iso_to_local(iso_str: Optional[str]) -> str:
    """Convert a UTC ISO-8601 string to the system's local timezone display string."""
    if not iso_str:
        return "-"
    ms = parse_time_to_ms(iso_str)
    if ms is None:
        return str(iso_str)
    return ms_to_local(ms)

