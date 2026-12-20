# `GET /` & `GET /api/health`

Check the Local REST API status, uptime, WebSocket sync state, daemon status, and active market configuration, or list all available endpoints.

- **Base URL:** `http://127.0.0.1:8080`

## Endpoints

- `GET /` — Returns API metadata and the list of available endpoints (including `GET /sse` and `POST /mcp`).
- `GET /api/health` (alias: `GET /health`) — Returns live service health and uptime.

## Examples

```bash
curl "http://127.0.0.1:8080/"
curl "http://127.0.0.1:8080/api/health"
```

## Response Example (`GET /api/health`)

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
  "local_api": { "running": true, "port": 8080 },
  "mcp_server": { "running": true, "port": 8080 },
  "sse": { "running": true, "port": 8080 },
  "started_at_utc": "2026-12-08T02:00:00Z",
  "uptime_sec": 342.15
}
```
