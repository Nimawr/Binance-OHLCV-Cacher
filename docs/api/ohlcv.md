# `GET /api/ohlcv` & `GET /api/ohlcv/<symbol>/<interval>`

Read cached OHLCV candlesticks for a symbol and timeframe. Supports full candle objects or token-efficient compact `[t, o, h, l, c, v]` arrays, as well as synthetic ratio pairs (`vs` or `btcpair`).

- **Base URL:** `http://127.0.0.1:8080`

## Query Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes (unless in path) | — | Trading pair or base asset (e.g. `BTCUSDT` or `BTC`) |
| `interval` | `string` | No | First saved interval or `"1h"` | Candlestick timeframe (can also be passed in path) |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"`, `"spot"`, or `"macro"` |
| `start_time` | `string` or `integer` | No | Unbounded | Inclusive earliest candle opening time (ISO-8601 date/datetime or Unix s/ms) |
| `end_time` | `string` or `integer` | No | Unbounded | Inclusive latest candle opening time (ISO-8601 date/datetime or Unix s/ms) |
| `limit` | `integer` | No | All cached (or `100` for `btcpair=1`) | When `start_time` is provided, takes the first `limit` matching candles; otherwise returns the latest `limit` candles |
| `closed_only` | `boolean` (`0`/`1`) | No | `0` | If `1`/`true`, return only closed candles |
| `format` | `string` | No | `"full"` | `"full"` for candle objects; `"compact"` for `[t, o, h, l, c, v]` arrays |
| `btcpair` | `boolean` (`0`/`1`) | No | `0` | If `1`/`true`, return both `coin_usdt` and `coin_btc` (Binance only) |
| `vs` | `string` | No | — | Denominator symbol for ratio candles (e.g. `vs=BTCUSDT`, Binance only) |

## Examples

```bash
# Standard query (full candle objects)
curl "http://127.0.0.1:8080/api/ohlcv?symbol=BTCUSDT&interval=1h&limit=20"

# Path-style lookup
curl "http://127.0.0.1:8080/api/ohlcv/SOLUSDT/15m?limit=50"

# Compact [t, o, h, l, c, v] array format
curl "http://127.0.0.1:8080/api/ohlcv?symbol=BTCUSDT&interval=1h&limit=20&format=compact"

# Coin/USDT + Coin/BTC pair
curl "http://127.0.0.1:8080/api/ohlcv?symbol=SOLUSDT&interval=1h&limit=20&btcpair=1&format=compact"

# Custom time range (start_time + limit priority)
curl "http://127.0.0.1:8080/api/ohlcv?symbol=BTCUSDT&interval=1h&start_time=2026-12-20T00:00:00Z&end_time=2026-12-20T08:00:00Z&limit=3"

# CRYPTOCAP macro index (auto-detected)
curl "http://127.0.0.1:8080/api/ohlcv?symbol=BTC.D&interval=1h&limit=20"
```

## Response Example (`format=compact`)

```json
{
  "meta": { "symbol": "BTCUSDT", "interval": "1h", "market": "futures" },
  "columns": ["t", "o", "h", "l", "c", "v"],
  "candles": [
    [1700000000000, 95100.0, 95320.0, 95050.0, 95280.0, 412.5],
    [1700003600000, 95280.0, 95500.0, 95200.0, 95420.0, 518.2]
  ]
}
```
