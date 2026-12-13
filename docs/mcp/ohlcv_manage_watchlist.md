# `ohlcv_manage_watchlist`

Add or remove symbols in the saved watchlist (`state.json`), with an option to delete cached OHLCV directories from disk when removing symbols.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `action` | `string` | Yes | — | `"add"` or `"remove"` |
| `symbols` | `array` | Yes | — | Non-empty list of symbols (e.g. `["SOLUSDT", "ETH"]`) |
| `delete_cache` | `boolean` | No | `false` | When `action` is `"remove"`, also delete cached OHLCV directories from disk |
| `market` | `string` | No | `"all"` | Which market cache to delete when `delete_cache=true` (`"futures"`, `"spot"`, or `"all"`), or target market when `validate=true` |
| `validate` | `boolean` | No | `false` | When `action` is `"add"`, verify each new symbol exists on Binance before adding and report rejected ones in `invalid_symbols` |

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
