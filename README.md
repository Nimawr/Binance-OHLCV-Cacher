![Binance OHLCV Cacher Banner](assets/banner.png)

# Binance OHLCV Cacher (v0.1.2)

A lightweight, **zero-dependency** Python tool for streaming and caching Binance **Spot** and **USD-M Futures** candlestick (OHLCV) data locally as JSON.

Manage your watchlist from an interactive Terminal UI (TUI), keep live data syncing in the background, and expose your local cache to scripts or AI assistants via the built-in **REST API** and **MCP Server**—all powered by the Python standard library with no `pip install` required.

---

## Screenshots

![Main Menu](assets/MainMenu.png)

![Watchlist](assets/WatchList.png)

---

## Features

- **Zero-Dependency:** Runs on pure Python 3.8+ standard library—no `pip install` needed.
- **Spot & USD-M Futures:** Switch between Binance Spot and Futures markets at any time.
- **Interactive Terminal UI (TUI):** Manage your watchlist, inspect live prices, and view candles with keyboard navigation.
- **Live WebSocket Streaming & Gap Backfill:** Streams real-time candlesticks and automatically detects and fills missing candle gaps via REST.
- **Technical Indicators & BTC Pairs:** Built-in `RSI(14)`, `EMA(20/50)`, `ATR(14)`, and automatic `coin/BTC` ratio pair caching.
- **Daemon Mode:** Keep WebSocket sync, Local REST API, and the MCP Server running in the background after closing the TUI.
- **Local REST API:** Serve cached candles, indicators, and watchlist data over HTTP (`127.0.0.1:8080`).
- **Local MCP Server:** Connect AI assistants (like Antigravity or Cursor) directly to your live cache and watchlist (`127.0.0.1:8081/mcp`).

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

The built-in **MCP (Model Context Protocol)** server lets AI assistants (such as Antigravity, Cursor, or other MCP-compatible clients) read your live cached market data, inspect multi-timeframe indicators, and manage your watchlist directly over HTTP.

- **Enable / Configure:** Open **Settings → MCP Server** inside the TUI to turn the server **ON / OFF** or change its port (default: `http://127.0.0.1:8081/mcp`).
- **Background Access:** When **Daemon Mode** is turned **ON**, the MCP server stays running in the background even after you close the TUI, so your AI assistant always has access to fresh data.
- **Fast Cache-First Reads:** Market data and summary tools read directly from your local cache for instant responses without waiting on external API calls.

### Available MCP Tools

| Tool | Description |
| :--- | :--- |
| `ohlcv_health` | Check service health, daemon status, WebSocket connection, and active market |
| `ohlcv_get` | Get cached candlestick data across one or more timeframes, with optional BTC pair data |
| `ohlcv_get_summary` | Get a quick price, percentage change, and indicator summary across multiple timeframes |
| `ohlcv_get_watchlist` | View your watchlist coins, their cached timeframes, and latest prices |
| `ohlcv_manage_watchlist` | Add or remove coins from your watchlist, with an option to delete their cached data |

### MCP Client Configuration

Add this to your MCP client configuration:

```json
{
  "mcpServers": {
    "binance-ohlcv": {
      "url": "http://127.0.0.1:8081/mcp"
    }
  }
}
```

---

## Local REST API Endpoints

The built-in local REST API lets your own trading scripts, bots, dashboards, or external apps read cached market data, indicators, and watchlist info over HTTP.

- **Enable / Configure:** Open **Settings → Local API** inside the TUI to turn the server **ON / OFF** or change its port (default: `http://127.0.0.1:8080`).
- **Background Access:** When **Daemon Mode** is turned **ON**, the REST API stays running in the background even after you close the TUI.
- **Zero Rate-Limit Pressure:** Endpoints serve data directly from your local cache for instant responses.

### Available Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | List all available API endpoints |
| `GET` | `/api/health` | Check server status, daemon state, active market, and WebSocket sync state |
| `GET` | `/api/watchlist` | View watchlist coins, cached USDT & BTC pair timeframes, and latest prices |
| `GET` | `/api/ohlcv` | Get cached candlesticks (supports `symbol`, `interval`, `limit`, `vs`, and `btcpair`) |
| `GET` | `/api/ohlcv/<SYMBOL>/<INTERVAL>` | Path-style candlestick lookup for a specific coin and timeframe |
| `GET` | `/api/summary` | Get a multi-timeframe price, percentage change, and indicator summary |

### Quick Example

```bash
curl "http://127.0.0.1:8080/api/ohlcv?symbol=BTCUSDT&interval=1h&limit=20"
```

---

## Configuration & Local Cache

- **Local Storage (`data/`):** All your watchlist settings, cached candlesticks, and background service logs are stored locally inside the `data/` folder in the project directory.
- **Candle Retention:** You can choose how many candles to keep per symbol and timeframe (`300`, `500`, `1000`, `Unlimited`, or a custom number), and clean up unused cache files at any time.
- **Daemon Mode (`Daemon: ON / OFF`):** Toggle directly from the Main Menu. When **ON**, exiting the TUI keeps your WebSocket stream, Local API, and MCP Server running in the background and reconnects automatically the next time you open the app.
- **Automatic Gap Repair:** Missing candle intervals are automatically detected and filled in the background so your cached history stays complete.
- **Technical Indicators:** `RSI(14)`, `EMA(20/50)`, and `ATR(14)` are calculated locally and available in the TUI.
- **Settings Menu:** Organized into four sections:
  - **Connection:** Connect/Disconnect WebSocket, Auto-Start on Launch, Market (`futures`/`spot`), Timeframes, HTTP Proxy
  - **Local API:** Start/stop local REST API server and configure port (`1–65535`)
  - **MCP Server:** Start/stop local HTTP MCP server and configure port (`1–65535`)
  - **General:** Screen Refresh mode/interval, Candle Limit, Cache Storage (disk usage, orphan cleanup, gap repair), Cache BTC Pair, Show Status

---

## License

This project is licensed under the [MIT License](LICENSE).

Created by **Nima Ramezani** ([@NimawR](https://github.com/NimawR)).
