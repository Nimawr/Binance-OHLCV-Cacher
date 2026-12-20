# `GET /sse`

Stream real-time price ticks and candle-close events over Server-Sent Events (SSE) directly from the active Binance WebSocket and TradingView CRYPTOCAP sync loops without polling.

- **Base URL:** `http://127.0.0.1:8080` (shared port with REST API and MCP `/mcp`)
- **Works in:** both TUI mode (embedded server) and Daemon Mode.
- **Toggle:** independently controlled via `sse_enabled` in Settings › Server.

## Query Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbols` | `string` | No | Watchlist (or `macro_symbols` for `market=macro`) | Comma-separated symbols (e.g. `SOLUSDT,AAVEUSDT` or `BTC.D,USDT.D`) |
| `intervals` | `string` | No | `1m` | Comma-separated intervals (e.g. `1m,5m,15m,1h,4h`) |
| `market` | `string` | No | `futures` | `"futures"`, `"spot"`, or `"macro"` (CRYPTOCAP) |

## Response Headers

- `Content-Type: text/event-stream`
- `Cache-Control: no-cache`
- `Connection: keep-alive`
- `X-Accel-Buffering: no`

## Event Format

Each update is emitted as a single-line JSON payload under event name `tick`:

```text
event: tick
data: {"symbol":"AAVEUSDT","market":"futures","interval":"15m","open":172.1,"high":173.0,"low":171.8,"close":172.5,"volume":1240.5,"is_closed":false,"ts":1734700000000}

```

Idle connections receive a `: ping` heartbeat comment approximately every 15 seconds.

## Examples

```bash
curl -N "http://127.0.0.1:8080/sse?symbols=SOLUSDT,AAVEUSDT&intervals=1m,15m&market=futures"
curl -N "http://127.0.0.1:8080/sse?symbols=BTC.D,USDT.D,TOTAL3&intervals=15m&market=macro"
```
