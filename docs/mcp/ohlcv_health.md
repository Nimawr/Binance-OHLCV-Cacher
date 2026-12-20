# `ohlcv_health`

Check the live health and status of the Binance OHLCV Cacher service, including daemon mode, WebSocket sync state, Local REST API, MCP server, and active market configuration.

- **Endpoint:** `http://127.0.0.1:8080/mcp`

## Parameters

No parameters required (`{}`).

## Request Example

```json
{
  "name": "ohlcv_health",
  "arguments": {}
}
```

## Response Example

```json
{
  "status": "ok",
  "service": "binance-ohlcv-cacher",
  "version": "0.4.3",
  "market": "futures",
  "intervals": ["15m", "1h", "4h", "1d"],
  "watchlist_count": 5,
  "daemon": {
    "enabled": true,
    "running": true,
    "pid": 12345,
    "started_at_utc": "2026-12-08T02:00:00Z"
  },
  "websocket": {
    "running": true,
    "connected": true
  },
  "local_api": {
    "running": true,
    "port": 8080
  },
  "mcp_server": {
    "running": true,
    "port": 8080
  },
  "sse": {
    "running": true,
    "port": 8080
  }
}
```
