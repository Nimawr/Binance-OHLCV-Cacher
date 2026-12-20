# `GET /api/summary`

Get a multi-timeframe summary of latest close price, window percentage change, and technical indicators (`RSI`, `EMA`, `SMA`, `MACD`, `ATR`) in a single request.

Each summary uses the trailing cached window (`300` candles by default, up to `1000` for long custom indicator periods; full range when `start_time`/`end_time` is provided). `candle_count` reports the number of candles used.

For a gapped window, `window_change_pct` is `null` and indicators use only the uninterrupted tail measured by `indicator_candle_count`.

- **Base URL:** `http://127.0.0.1:8080`

## Query Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `BTCUSDT` or `BTC`) |
| `intervals` | `string` | No | Saved intervals or `15m,1h,4h,1d` | Comma-separated timeframes |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"`, `"spot"`, or `"macro"` |
| `start_time` | `string` or `integer` | No | Unbounded | Inclusive earliest candle opening time (ISO-8601 date/datetime or Unix s/ms) |
| `end_time` | `string` or `integer` | No | Unbounded | Inclusive latest candle opening time (ISO-8601 date/datetime or Unix s/ms) |
| `as_of` | `string` or `integer` | No | Live | Point-in-time replay cutoff (ISO-8601 date/datetime or Unix s/ms). Cannot be combined with `start_time` or `end_time`; reconstructs unclosed HTF bars from cached `1m` candles and never triggers live fetches |
| `closed_only` | `boolean` (`0`/`1`) | No | `0` | If `1`/`true`, summarize and compute indicators using only closed candles |
| `btcpair` | `boolean` (`0`/`1`) | No | `0` | If `1`/`true`, include summaries for both `coin_usdt` and `coin_btc` |
| `indicators` | `string` | No | All defaults | Comma-separated indicator names (e.g. `indicators=ema9,ema21,sma200,macd`) |
| `ema` | `string` | No | — | Comma-separated EMA periods (e.g. `ema=9,21,55`) |
| `sma` | `string` | No | — | Comma-separated SMA periods (e.g. `sma=50,200`) |
| `rsi` | `string` | No | — | Comma-separated RSI periods (e.g. `rsi=7,14`) |
| `atr` | `string` | No | — | Comma-separated ATR periods (e.g. `atr=14`) |
| `macd` | `string` | No | — | `1` for `(12,26,9)` or `fast,slow,signal` (e.g. `macd=8,21,5`) |

## Examples

```bash
# Full multi-timeframe summary
curl "http://127.0.0.1:8080/api/summary?symbol=BTCUSDT&intervals=15m,1h,4h"

# Filtered via 'indicators' list
curl "http://127.0.0.1:8080/api/summary?symbol=ETHUSDT&intervals=1h,4h&indicators=ema9,ema21,rsi14,macd"

# Custom periods including custom MACD
curl "http://127.0.0.1:8080/api/summary?symbol=ETHUSDT&intervals=1h,4h&ema=9,21&macd=8,21,5"
```

## Response Example

```json
{
  "symbol": "ETHUSDT",
  "market": "futures",
  "btcpair": false,
  "intervals": ["1h", "4h"],
  "timeframes": {
    "1h": {
      "status": "ok",
      "candle_count": 300,
      "latest_close": 3420.5,
      "latest_time_utc": "2026-12-08T06:00:00Z",
      "window_change_pct": 2.451,
      "indicators": {
        "ema9": 3412.4,
        "ema21": 3401.8,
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
