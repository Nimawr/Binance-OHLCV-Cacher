# `ohlcv_indicators`

Compute technical indicators (`EMA`, `SMA`, `MACD`, `RSI`, `ATR`, `atr_pct`) from local cached candles with custom periods and optional historical tail values (`history`) for trend and crossover analysis.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `BTCUSDT` or `BTC`) |
| `interval` | `string` | No | First saved interval or `"1h"` | Candlestick timeframe (`15m`, `1h`, `4h`, `1d`, etc.) |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"` or `"spot"` for Binance; `"macro"` for CRYPTOCAP |
| `start_time` | `string` or `integer` | No | Unbounded | Earliest candle opening time, inclusive |
| `end_time` | `string` or `integer` | No | Unbounded | Latest candle opening time, inclusive |
| `as_of` | `string` or `integer` | No | Live | Point-in-time replay cutoff (ISO-8601 date/datetime or Unix s/ms). Cannot be combined with `start_time` or `end_time`; reconstructs unclosed HTF bars from cached `1m` candles and never triggers live fetches |
| `closed_only` | `boolean` | No | `false` | Use only closed candles, including the indicator input window and returned history |
| `btcpair` | `boolean` | No | `false` | If `true`, compute indicators for both `coin_usdt` and `coin_btc` (`not_applicable` for `cryptocap`/`macro`) |
| `indicators` | `array \| object` | No | All defaults | List of names (`["ema9", "ema21", "macd"]`) or object (`{"ema": [9, 21], "sma": [50, 200], "macd": {"fast": 12, "slow": 26, "signal": 9}}`) |
| `history` | `integer` | No | `1` | Trailing values count (`1–200`). `1` returns latest scalars; `>1` returns lists aligned with `timestamps` |

Each available pair reports [data quality](ohlcv_get.md#data-quality) for the full indicator input window. The `history` parameter controls how many indicator values are returned.

The server attempts [cache gap repair](ohlcv_get.md#time-range) before computing indicators. If a gap remains, indicators use only the uninterrupted tail. `indicator_candle_count` reports its length. History stops at the gap and may contain fewer values than requested. Values with insufficient inputs are `null`.

## Request Example

```json
{
  "name": "ohlcv_indicators",
  "arguments": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "closed_only": true,
    "indicators": {
      "ema": [9, 21],
      "sma": [50, 200],
      "macd": { "fast": 12, "slow": 26, "signal": 9 }
    },
    "history": 3
  }
}
```

## Response Example

```json
{
  "symbol": "BTCUSDT",
  "interval": "1h",
  "exchange": "binance",
  "market": "futures",
  "btcpair": false,
  "closed_only": true,
  "history": 3,
  "status": "ok",
  "candle_count": 300,
  "latest_close": 95420.0,
  "latest_time_utc": "2026-12-08T06:00:00Z",
  "data_quality": { "status": "continuous", "fetched_at_utc": "2026-12-08T07:01:00Z", "missing_candle_count": 0, "contiguous_tail_count": 300, "latest_candle_closed": true },
  "indicators": {
    "timestamps": [1700000000000, 1700003600000, 1700007200000],
    "ema9": [95180.5, 95240.1, 95380.4],
    "ema21": [94995.2, 95040.7, 95140.1],
    "sma50": [94110.0, 94155.2, 94201.6],
    "sma200": [91850.3, 91880.7, 91912.4],
    "macd": {
      "macd": [120.4, 138.2, 155.9],
      "signal": [105.1, 111.7, 120.5],
      "histogram": [15.3, 26.5, 35.4]
    }
  }
}
```
