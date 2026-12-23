![Binance OHLCV Cacher demo](assets/intro.gif)

# Binance OHLCV Cacher (v0.4.3)

A zero-dependency Python tool to stream and cache Binance Spot/Futures and CRYPTOCAP OHLCV data locally, managed via a Terminal UI and exposed over a single-port **REST API**, **SSE stream**, and **MCP server**.

---

## Screenshots

| | |
| :---: | :---: |
| ![Home](assets/Home.png)<br>**Home** | ![Watchlist](assets/WatchList.png)<br>**Watchlist** |
| ![History](assets/History.png)<br>**History** | ![MCP Chart](assets/Chart.png)<br>**MCP Chart** |

---

## Requirements

- **Python 3.8+** (no third-party packages required)

---

## Quick Start

### Clone the Repository

```bash
git clone https://github.com/Nimawr/Binance-OHLCV-Cacher.git
cd Binance-OHLCV-Cacher
```

### Run

```bash
python3 main.py
```

---

## Local MCP Server (HTTP)

The built-in **MCP (Model Context Protocol)** server lets AI assistants (such as Antigravity, Cursor, or other MCP-compatible clients) read your live cached market data, inspect multi-timeframe indicators, and render candlestick charts directly over HTTP.

- **Endpoint:** `http://127.0.0.1:8080/mcp` (toggle independently in **Settings → Server → MCP Server**).

Use the [Binance OHLCV MCP skill](skills/binance-ohlcv-mcp/SKILL.md) to teach an AI agent how to choose tools, interpret cached data, and render charts. Load the skill in your agent's skill directory and connect the MCP server using the client configuration below.

### Available MCP Tools

| Tool | Description |
| :--- | :--- |
| [`ohlcv_health`](docs/mcp/ohlcv_health.md) | Service health, daemon, WebSocket, and active market status |
| [`ohlcv_get`](docs/mcp/ohlcv_get.md) | Cached candles in compact `[t, o, h, l, c, v]` format (+ optional BTC pair) |
| [`ohlcv_indicators`](docs/mcp/ohlcv_indicators.md) | Compute [indicators](#technical-indicators) with custom periods & `history` |
| [`ohlcv_chart`](docs/mcp/ohlcv_chart.md) | Render candlestick charts for up to four symbols and four timeframes in one PNG |
| [`ohlcv_get_summary`](docs/mcp/ohlcv_get_summary.md) | Multi-timeframe price, % change, and customizable indicators |
| [`ohlcv_get_watchlist`](docs/mcp/ohlcv_get_watchlist.md) | Watchlist coins, cached timeframes, and latest prices |

### MCP Client Configuration

Add this to your MCP client configuration:

```json
{
  "mcpServers": {
    "binance-ohlcv": {
      "url": "http://127.0.0.1:8080/mcp"
    }
  }
}
```

---

## Local REST API Endpoints

The built-in local REST API lets your trading scripts, bots, dashboards, or external apps read cached market data over HTTP.

- **Enable / Configure:** Toggle **REST API** in **Settings → Server** (default: `http://127.0.0.1:8080`).

### Available Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | [`/`](docs/api/health.md) | List all available endpoints and active service flags |
| `GET` | [`/api/health`](docs/api/health.md) | Server, daemon, WebSocket, MCP, and SSE status |
| `GET` | [`/api/watchlist`](docs/api/watchlist.md) | Watchlist coins, CRYPTOCAP indices, cached timeframes, and latest prices |
| `GET` | [`/api/ohlcv`](docs/api/ohlcv.md) | Cached candles (`full` or `compact`, `vs`, `btcpair`) |
| `GET` | [`/api/ohlcv/<SYMBOL>/<INTERVAL>`](docs/api/ohlcv.md) | Path-style candle lookup per coin and timeframe |
| `GET` | [`/api/indicators`](docs/api/indicators.md) | Compute [indicators](#technical-indicators) with custom periods & `history` |
| `GET` | [`/api/summary`](docs/api/summary.md) | Multi-timeframe price, % change, and customizable indicators |

---

## Live SSE Stream

Push real-time price ticks and candle-close events directly from the active Binance (`futures`/`spot`) and TradingView CRYPTOCAP sync loops over Server-Sent Events (SSE).

- **Enable / Configure:** Toggle **SSE Stream** in **Settings → Server** (default: `http://127.0.0.1:8080/sse`).
- **Endpoint:** [`GET /sse`](docs/api/stream.md) — optional query params: `symbols`, `intervals`, `market`.

---

## Technical Indicators

All indicators are computed locally in pure Python and support custom periods and historical tail values (`history`) via the MCP Server and Local REST API.

| Indicator | Default | Description |
| :--- | :--- | :--- |
| [`EMA`](docs/indicators/ema.md) | `20, 50, 200` | Exponential Moving Average |
| [`SMA`](docs/indicators/sma.md) | `20, 50, 200` | Simple Moving Average |
| [`MACD`](docs/indicators/macd.md) | `12, 26, 9` | Moving Average Convergence Divergence (line, signal, histogram) |
| [`RSI`](docs/indicators/rsi.md) | `14` | Wilder's Relative Strength Index |
| [`ATR`](docs/indicators/atr.md) | `14` | Wilder's Average True Range (`atr14` & `atr_pct`) |

---

## License

This project is licensed under the [MIT License](LICENSE).

Created by **Nima Ramezani** ([@NimawR](https://github.com/NimawR)).
