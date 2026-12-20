# `ohlcv_get_watchlist`

List saved watchlist symbols, configured timeframes, cached USDT and `vs_BTCUSDT` intervals per symbol, and latest cached close prices.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"`, `"spot"`, or `"macro"` |
| `symbol` | `string` | No | Full watchlist | Saved symbol to look up (e.g. `SOL`, `SOLUSDT`, `BTC.D`) |

When querying the default Binance watchlist without a `symbol` filter or explicit `exchange`, the response also includes `macro_symbols` with cached CRYPTOCAP indices.

With `symbol`, the response contains at most one entry. Its `cache_details` object maps each cached USDT timeframe to its `candle_count` and `fetched_at_utc`. A missing update timestamp is returned as `null`. A symbol outside the watchlist returns `count: 0` and an empty `symbols` array. The top-level `intervals` are the configured timeframes, and `cached_intervals` lists the ones with candles.

`latest_close` and `latest_time_utc` describe the newest cached USDT candle by opening time. When timeframes share that opening time, the most recently updated cache takes precedence.

## Request Example

```json
{
  "name": "ohlcv_get_watchlist",
  "arguments": {
    "exchange": "binance",
    "market": "futures",
    "symbol": "SOL"
  }
}
```

## Response Example

```json
{
  "exchange": "binance",
  "market": "futures",
  "intervals": ["15m", "1h", "4h", "1d"],
  "count": 1,
  "symbols": [
    {
      "symbol": "SOLUSDT",
      "cached_intervals": ["1h"],
      "btcpair_cached": true,
      "cached_btc_pair_intervals": ["1h"],
      "latest_close": 182.45,
      "latest_time_utc": "2026-12-08T06:00:00Z",
      "cache_details": {
        "1h": {"candle_count": 300, "fetched_at_utc": "2026-12-08T06:25:00Z"}
      }
    }
  ]
}
```
