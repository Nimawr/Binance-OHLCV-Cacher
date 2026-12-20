# `GET /api/watchlist`

List saved watchlist symbols, configured timeframes, cached USDT and `vs_BTCUSDT` intervals per symbol, latest cached close prices, and the configured `cache_limit`.

- **Base URL:** `http://127.0.0.1:8080`

## Query Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` |
| `market` | `string` | No | Saved market / Auto | `"futures"`, `"spot"`, or `"macro"` |
| `symbol` | `string` | No | Full watchlist | Filter to one saved symbol (e.g. `BTCUSDT`, `BTC.D`) |

## Example

```bash
curl "http://127.0.0.1:8080/api/watchlist?market=futures"
```

When querying the default Binance watchlist without a `symbol` filter or explicit `exchange`, the response also includes `macro_symbols` with cached CRYPTOCAP indices.

## Response Example

```json
{
  "exchange": "binance",
  "market": "futures",
  "intervals": ["15m", "1h", "4h", "1d"],
  "count": 2,
  "cache_limit": 500,
  "symbols": [
    {
      "symbol": "BTCUSDT",
      "cached_intervals": ["15m", "1h", "4h", "1d"],
      "btcpair_cached": false,
      "cached_btc_pair_intervals": [],
      "latest_close": 95420.0,
      "latest_time_utc": "2026-12-08T06:00:00Z"
    }
  ],
  "macro_symbols": [
    {
      "symbol": "BTC.D",
      "cached_intervals": ["15m", "1h", "4h", "1d"],
      "btcpair_cached": false,
      "cached_btc_pair_intervals": [],
      "latest_close": 58.4,
      "latest_time_utc": "2026-12-08T06:00:00Z"
    }
  ]
}
```
