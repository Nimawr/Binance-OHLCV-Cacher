# `ohlcv_get_watchlist`

List saved watchlist symbols, configured timeframes, cached USDT and `vs_BTCUSDT` intervals per symbol, and latest cached close prices.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `market` | `string` | No | Saved market | `"futures"` or `"spot"` |

## Request Example

```json
{
  "name": "ohlcv_get_watchlist",
  "arguments": {
    "market": "futures"
  }
}
```

## Response Example

```json
{
  "market": "futures",
  "intervals": ["15m", "1h", "4h", "1d"],
  "count": 2,
  "symbols": [
    {
      "symbol": "BTCUSDT",
      "cached_intervals": ["15m", "1h", "4h", "1d"],
      "btcpair_cached": false,
      "cached_btc_pair_intervals": [],
      "latest_close": 95420.0,
      "latest_time_utc": "2026-12-08T06:00:00Z"
    },
    {
      "symbol": "SOLUSDT",
      "cached_intervals": ["15m", "1h", "4h"],
      "btcpair_cached": true,
      "cached_btc_pair_intervals": ["15m", "1h", "4h"],
      "latest_close": 182.45,
      "latest_time_utc": "2026-12-08T06:00:00Z"
    }
  ]
}
```
