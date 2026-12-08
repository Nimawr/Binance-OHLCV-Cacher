# `ohlcv_get_summary`

Summarize latest price, window percentage change, and technical indicators (`RSI`, `EMA`, `SMA`, `MACD`, `ATR`) across multiple timeframes in a single call. Supports filtering or customizing indicator periods via `indicators`, and optional `coin/BTC` via `btcpair`.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `BTCUSDT` or `BTC`) |
| `intervals` | `array` | No | Saved intervals or `["15m","1h","4h","1d"]` | Timeframes to summarize |
| `market` | `string` | No | Saved market | `"futures"` or `"spot"` |
| `btcpair` | `boolean` | No | `false` | If `true`, include summaries for both `coin_usdt` and `coin_btc` |
| `indicators` | `array \| object` | No | All defaults | Filter or customize indicators (e.g. `["ema9", "ema21", "macd"]` or `{"ema": [9, 21], "sma": [50], "macd": {"fast": 12, "slow": 26, "signal": 9}}`) |

## Request Example

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "ETHUSDT",
    "intervals": ["15m", "1h", "4h"],
    "indicators": ["ema9", "ema21", "sma200", "rsi14", "macd"]
  }
}
```

## Response Example

```json
{
  "symbol": "ETHUSDT",
  "market": "futures",
  "btcpair": false,
  "intervals": ["15m", "1h", "4h"],
  "timeframes": {
    "15m": {
      "status": "ok",
      "candle_count": 300,
      "latest_close": 3420.5,
      "latest_time_utc": "2026-12-08T06:15:00Z",
      "window_change_pct": 1.842,
      "indicators": {
        "ema9": 3412.4,
        "ema21": 3401.8,
        "sma200": 3340.1,
        "rsi14": 61.3,
        "macd": {
          "macd": 8.42,
          "signal": 6.15,
          "histogram": 2.27
        }
      }
    }
  }
}
```
