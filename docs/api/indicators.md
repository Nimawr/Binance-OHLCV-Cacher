# `GET /api/indicators`

Compute technical indicators (`EMA`, `SMA`, `MACD`, `RSI`, `ATR`) from local cached candles with custom periods and optional `history` tail values.

- **Base URL:** `http://127.0.0.1:8080`

## Query Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `BTCUSDT` or `BTC`) |
| `interval` | `string` | No | First saved interval or `"1h"` | Candlestick timeframe |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"`, `"spot"`, or `"macro"` |
| `start_time` | `string` or `integer` | No | Unbounded | Inclusive earliest candle opening time (ISO-8601 date/datetime or Unix s/ms) |
| `end_time` | `string` or `integer` | No | Unbounded | Inclusive latest candle opening time (ISO-8601 date/datetime or Unix s/ms) |
| `as_of` | `string` or `integer` | No | Live | Point-in-time replay cutoff (ISO-8601 date/datetime or Unix s/ms). Cannot be combined with `start_time` or `end_time`; reconstructs unclosed HTF bars from cached `1m` candles and never triggers live fetches |
| `closed_only` | `boolean` (`0`/`1`) | No | `0` | If `1`/`true`, compute indicators and returned history using only closed candles |
| `btcpair` | `boolean` (`0`/`1`) | No | `0` | If `1`/`true`, compute for both `coin_usdt` and `coin_btc` |
| `history` | `integer` | No | `1` | Trailing values count (`1–200`). `>1` returns lists aligned with `timestamps` |
| `ema` | `string` | No | — | Comma-separated EMA periods (e.g. `ema=9,21,55`) |
| `sma` | `string` | No | — | Comma-separated SMA periods (e.g. `sma=50,200`) |
| `rsi` | `string` | No | — | Comma-separated RSI periods (e.g. `rsi=7,14`) |
| `atr` | `string` | No | — | Comma-separated ATR periods (e.g. `atr=14`) |
| `macd` | `string` | No | — | `1` for `(12,26,9)` or `fast,slow,signal` (e.g. `macd=12,26,9`) |

> If none of `ema`, `sma`, `rsi`, `atr`, or `macd` are provided, all default indicators (`rsi14`, `ema20/50/200`, `sma20/50/200`, `macd`, `atr14`, `atr_pct`) are returned.

## Examples

```bash
# Default indicators (latest values)
curl "http://127.0.0.1:8080/api/indicators?symbol=BTCUSDT&interval=1h"

# Custom periods + 5-candle history
curl "http://127.0.0.1:8080/api/indicators?symbol=BTCUSDT&interval=1h&ema=9,21&sma=50,200&macd=12,26,9&history=5"
```

## Response Example (`history=5`)

```json
{
  "symbol": "BTCUSDT",
  "interval": "1h",
  "market": "futures",
  "btcpair": false,
  "history": 5,
  "status": "ok",
  "candle_count": 300,
  "latest_close": 95420.0,
  "latest_time_utc": "2026-12-08T06:00:00Z",
  "indicators": {
    "timestamps": [1700000000000, 1700003600000, 1700007200000, 1700010800000, 1700014400000],
    "ema9": [95100.2, 95180.5, 95240.1, 95310.8, 95380.4],
    "ema21": [94950.0, 94995.2, 95040.7, 95090.3, 95140.1],
    "sma50": [94065.0, 94110.0, 94155.2, 94201.6, 94248.3],
    "sma200": [91820.1, 91850.3, 91880.7, 91912.4, 91944.0],
    "macd": {
      "macd": [98.1, 108.5, 120.4, 138.2, 155.9],
      "signal": [91.2, 96.8, 105.1, 111.7, 120.5],
      "histogram": [6.9, 11.7, 15.3, 26.5, 35.4]
    }
  }
}
```
