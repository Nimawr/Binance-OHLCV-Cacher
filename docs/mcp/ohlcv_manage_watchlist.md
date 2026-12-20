# `ohlcv_manage_watchlist`

Add or remove symbols in the saved watchlist (`state.json`), with an option to delete cached OHLCV directories from disk when removing symbols.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `action` | `string` | Yes | — | `"add"` or `"remove"` |
| `symbols` | `array` | Yes | — | Non-empty list of symbols (e.g. `["SOLUSDT", "ETH"]` or macro indices like `["BTC.D", "USDT.D"]`) |
| `delete_cache` | `boolean` | No | `false` | When `action` is `"remove"`, also delete cached OHLCV directories from disk |
| `market` | `string` | No | `"all"` | Which market cache to delete when `delete_cache=true` (`"futures"`, `"spot"`, `"macro"`, or `"all"`), or target Binance market when `validate=true` |
| `validate` | `boolean` | No | `false` | When `action` is `"add"`, verify Binance symbols exist before adding and report rejected ones in `invalid_symbols` (macro symbols skip Binance REST validation) |

## Request Example

```json
{
  "name": "ohlcv_manage_watchlist",
  "arguments": {
    "action": "add",
    "symbols": ["ETH", "AVAXUSDT"]
  }
}
```

## Response Example

```json
{
  "action": "add",
  "changed": ["ETHUSDT", "AVAXUSDT"],
  "watchlist": ["BTCUSDT", "SOLUSDT", "ETHUSDT", "AVAXUSDT"],
  "count": 4
}
```
