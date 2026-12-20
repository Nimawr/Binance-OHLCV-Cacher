"""Exchange and market registry for multi-exchange support (currently Binance & CRYPTOCAP)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from core.config import is_macro_symbol, normalize_symbol, split_exchange_symbol


@dataclass(frozen=True)
class ExchangeSpec:
    name: str
    markets: Tuple[str, ...]
    default_market: str
    supports_ratio: bool = False


EXCHANGE_REGISTRY: Dict[str, ExchangeSpec] = {
    "binance": ExchangeSpec(
        name="binance",
        markets=("futures", "spot"),
        default_market="futures",
        supports_ratio=True,
    ),
    "cryptocap": ExchangeSpec(
        name="cryptocap",
        markets=("macro",),
        default_market="macro",
        supports_ratio=False,
    ),
}

DEFAULT_EXCHANGE = "binance"
VALID_EXCHANGES: Tuple[str, ...] = tuple(EXCHANGE_REGISTRY.keys())
VALID_MARKETS: Tuple[str, ...] = tuple(
    market for spec in EXCHANGE_REGISTRY.values() for market in spec.markets
)
BINANCE_MARKETS: Tuple[str, ...] = EXCHANGE_REGISTRY["binance"].markets

_MARKET_TO_EXCHANGE: Dict[str, str] = {
    market: spec.name
    for spec in EXCHANGE_REGISTRY.values()
    for market in spec.markets
}


def normalize_exchange(raw_exchange: str) -> str:
    """Validate and normalize an exchange name."""
    ex = str(raw_exchange).strip().lower()
    if ex not in EXCHANGE_REGISTRY:
        raise ValueError(
            f"Unsupported exchange '{raw_exchange}'. Must be one of: {', '.join(VALID_EXCHANGES)}."
        )
    return ex


def normalize_market(raw_market: str) -> str:
    """Validate and normalize a market name."""
    mkt = str(raw_market).strip().lower()
    if mkt not in _MARKET_TO_EXCHANGE:
        raise ValueError(
            f"Unsupported market '{raw_market}'. Must be one of: {', '.join(VALID_MARKETS)}."
        )
    return mkt


def exchange_for_market(market: str) -> str:
    """Return the exchange name owning `market` (defaults to 'binance' for unknown legacy names)."""
    return _MARKET_TO_EXCHANGE.get(str(market).strip().lower(), DEFAULT_EXCHANGE)


def supports_ratio(exchange_or_market: str) -> bool:
    """Return True if the given exchange or market supports synthetic COIN/BTC ratio pairs."""
    key = str(exchange_or_market).strip().lower()
    spec = EXCHANGE_REGISTRY.get(key)
    if spec is None:
        spec = EXCHANGE_REGISTRY.get(_MARKET_TO_EXCHANGE.get(key, ""))
    return bool(spec and spec.supports_ratio)


def resolve_exchange_and_market(
    symbol: Optional[str] = None,
    *,
    exchange: Optional[str] = None,
    market: Optional[str] = None,
    default_market: str = "futures",
) -> Tuple[str, str]:
    """Resolve and validate `(exchange, market)` for a request.

    Rules:
    - If `symbol` is a known CRYPTOCAP macro index (e.g. BTC.D, TOTAL3) and neither
      `exchange` nor `market` was explicitly requested as binance/spot/futures,
      automatically route to `('cryptocap', 'macro')`.
    - If `exchange` is provided, validate that `market` (when given) belongs to it,
      otherwise pick the exchange's default market.
    - If only `market` is provided, infer its owning exchange from `EXCHANGE_REGISTRY`.
    """
    raw_ex = str(exchange).strip().lower() if exchange else ""
    raw_mkt = str(market).strip().lower() if market else ""

    norm_sym = ""
    explicit_ex: Optional[str] = None
    if symbol and str(symbol).strip():
        explicit_ex, _ = split_exchange_symbol(str(symbol))
        norm_sym = normalize_symbol(str(symbol))
    if not raw_ex and explicit_ex in EXCHANGE_REGISTRY:
        raw_ex = explicit_ex
    macro_sym = bool(norm_sym) and is_macro_symbol(norm_sym)

    if not raw_ex and not raw_mkt:
        if macro_sym:
            return "cryptocap", "macro"
        eff_mkt = normalize_market(default_market)
        return exchange_for_market(eff_mkt), eff_mkt

    if raw_ex:
        eff_ex = normalize_exchange(raw_ex)
        spec = EXCHANGE_REGISTRY[eff_ex]
        if raw_mkt:
            eff_mkt = normalize_market(raw_mkt)
            if eff_mkt not in spec.markets:
                raise ValueError(
                    f"Market '{eff_mkt}' is not valid for exchange '{eff_ex}'. "
                    f"Valid markets: {', '.join(spec.markets)}."
                )
            return eff_ex, eff_mkt
        return eff_ex, spec.default_market

    eff_mkt = normalize_market(raw_mkt)
    eff_ex = exchange_for_market(eff_mkt)
    if macro_sym and eff_ex == "binance":
        return "cryptocap", "macro"
    return eff_ex, eff_mkt
