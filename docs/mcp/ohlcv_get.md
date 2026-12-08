# `ohlcv_get`

Fetch cached OHLCV candlestick data for a Binance symbol across one or more timeframes, each with its own candle limit, in compact `[t, o, h, l, c, v]` array format to minimize token usage. Optionally include synthetic `coin/BTC` ratio candles via `btcpair`.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `SOLUSDT` or `SOL`) |
| `timeframes` | `array` | No | `[{"interval": "1h", "limit": 100}]` | List of `{"interval": string, "limit": int (1–1000)}` objects |
| `market` | `string` | No | Saved market | `"futures"` or `"spot"` |
| `btcpair` | `boolean` | No | `false` | If `true`, return both `coin_usdt` and `coin_btc` (`coin/BTCUSDT` ratio) |

## Compact Candle Format

Each timeframe returns:
- `columns`: `["t", "o", "h", "l", "c", "v"]` (`timestamp_ms`, `open`, `high`, `low`, `close`, `volume`)
- `candles`: Array of 6-element arrays `[t, o, h, l, c, v]`

## Request Example

```json
{
  "name": "ohlcv_get",
  "arguments": {
    "symbol": "SOL",
    "timeframes": [
      { "interval": "1h", "limit": 3 },
      { "interval": "4h", "limit": 2 }
    ],
    "btcpair": true
  }
}
```

## Response Example

```json
{
  "symbol": "SOLUSDT",
  "market": "futures",
  "btcpair": true,
  "timeframes": {
    "1h": {
      "coin_usdt": {
        "status": "ok",
        "limit": 3,
        "data": {
          "meta": { "symbol": "SOLUSDT", "interval": "1h", "market": "futures" },
          "columns": ["t", "o", "h", "l", "c", "v"],
          "candles": [
            [1700000000000, 180.1, 181.5, 179.8, 181.2, 12450.0],
            [1700003600000, 181.2, 182.9, 180.9, 182.4, 15100.0],
            [1700007200000, 182.4, 183.1, 181.7, 182.9, 9800.0]
          ]
        }
      },
      "coin_btc": {
        "status": "ok",
        "limit": 3,
        "data": {
          "meta": { "symbol": "SOLUSDT/BTCUSDT", "synthetic": true, "interval": "1h" },
          "columns": ["t", "o", "h", "l", "c", "v"],
          "candles": [
            [1700000000000, 0.00189, 0.00191, 0.00188, 0.00190, 12450.0],
            [1700003600000, 0.00190, 0.00192, 0.00189, 0.00191, 15100.0],
            [1700007200000, 0.00191, 0.00193, 0.00190, 0.00192, 9800.0]
          ]
        }
      }
    }
  }
}
```
