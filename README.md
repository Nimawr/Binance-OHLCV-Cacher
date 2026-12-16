![Binance OHLCV Cacher Banner](assets/banner.png)

# Binance OHLCV Cacher (v0.4.0)

A lightweight, **zero-dependency** Python tool for streaming and caching Binance **Spot** and **USD-M Futures** candlestick (OHLCV) data locally as JSON.

Manage your watchlist from an interactive Terminal UI (TUI), keep live data syncing in the background, and expose your local cache to scripts or AI assistants via the built-in **REST API** and **MCP Server**—all powered by the Python standard library with no `pip install` required.

---

## Screenshots

| | |
| :---: | :---: |
| ![Home](assets/Home.png)<br>**Home** | ![Watchlist](assets/WatchList.png)<br>**Watchlist** |
| ![History](assets/History.png)<br>**History** | ![MCP Chart](assets/Chart.png)<br>**MCP Chart** |

---

## Features

- **Zero-Dependency:** Runs on pure Python 3.8+ standard library—no `pip install` needed.
- **Spot & USD-M Futures:** Switch between Binance Spot and Futures markets at any time.
- **Interactive Terminal UI (TUI):** Manage your watchlist, inspect live prices, and view candles with keyboard navigation.
- **Live WebSocket Streaming & Gap Backfill:** Streams real-time candlesticks and automatically detects and fills missing candle gaps via REST.
- **Technical Indicators & BTC Pairs:** Built-in technical indicators (with custom periods & history via API/MCP), plus automatic `coin/BTC` ratio pair caching.
- **Daemon Mode:** Keep WebSocket sync, Local REST API, and the MCP Server running in the background after closing the TUI.
- **Local REST API:** Serve cached candles, indicators, and watchlist data over HTTP (`127.0.0.1:8080`).
- **Local MCP Server:** Connect AI assistants (like Antigravity or Cursor) directly to your live cache, watchlist, and native PNG candlestick charts (`127.0.0.1:8081/mcp`).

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
- **Cache-first reads:** Market data and summary tools use the local cache. When they find missing candles inside cached history, the server tries to fetch the exact interval from Binance and repairs the cache before responding.

Use the [Binance OHLCV MCP skill](skills/binance-ohlcv-mcp/SKILL.md) to teach an AI agent how to choose tools, interpret cached data, render charts, and manage the watchlist. Load the skill in your agent's skill directory and connect the MCP server using the client configuration below.

### Available MCP Tools

| Tool | Description |
| :--- | :--- |
| [`ohlcv_health`](docs/mcp/ohlcv_health.md) | Service health, daemon, WebSocket, and active market status |
| [`ohlcv_get`](docs/mcp/ohlcv_get.md) | Cached candles in compact `[t, o, h, l, c, v]` format (+ optional BTC pair) |
| [`ohlcv_indicators`](docs/mcp/ohlcv_indicators.md) | Compute [indicators](#technical-indicators) with custom periods & `history` |
| [`ohlcv_chart`](docs/mcp/ohlcv_chart.md) | Render a clean dark-mode candlestick PNG chart as a native MCP image |
| [`ohlcv_get_summary`](docs/mcp/ohlcv_get_summary.md) | Multi-timeframe price, % change, and customizable indicators |
| [`ohlcv_get_watchlist`](docs/mcp/ohlcv_get_watchlist.md) | Watchlist coins, cached timeframes, and latest prices |
| [`ohlcv_manage_watchlist`](docs/mcp/ohlcv_manage_watchlist.md) | Add/remove watchlist coins and optionally clear cache |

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
| `GET` | [`/`](docs/api/health.md) | List all available endpoints |
| `GET` | [`/api/health`](docs/api/health.md) | Server, daemon, WebSocket, and market status |
| `GET` | [`/api/watchlist`](docs/api/watchlist.md) | Watchlist coins, cached timeframes, and latest prices |
| `GET` | [`/api/ohlcv`](docs/api/ohlcv.md) | Cached candles (`full` or `compact`, `vs`, `btcpair`) |
| `GET` | [`/api/ohlcv/<SYMBOL>/<INTERVAL>`](docs/api/ohlcv.md) | Path-style candle lookup per coin and timeframe |
| `GET` | [`/api/indicators`](docs/api/indicators.md) | Compute [indicators](#technical-indicators) with custom periods & `history` |
| `GET` | [`/api/summary`](docs/api/summary.md) | Multi-timeframe price, % change, and customizable indicators |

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

## Configuration & Local Cache

- **Local Storage (`data/`):** All your watchlist settings, cached candlesticks, and background service logs are stored locally inside the `data/` folder in the project directory.
- **Candle Retention:** You can choose how many candles to keep per symbol and timeframe (`300`, `500`, `1000`, `Unlimited`, or a custom number), and clean up unused cache files at any time.
- **Daemon Mode (`Daemon: ON / OFF`):** Toggle directly from the Main Menu. When **ON**, exiting the TUI keeps your WebSocket stream, Local API, and MCP Server running in the background and reconnects automatically the next time you open the app.
- **Automatic Gap Repair:** Missing candle intervals are automatically detected and filled in the background so your cached history stays complete.
- **Technical Indicators:** Calculated locally, with custom periods and historical series available via MCP and REST API.
- **Settings Menu:** Organized into four sections:
  - **Connection:** Connect/Disconnect WebSocket, Auto-Start on Launch, Market (`futures`/`spot`), Timeframes, HTTP Proxy
  - **Local API:** Start/stop local REST API server and configure port (`1–65535`)
  - **MCP Server:** Start/stop local HTTP MCP server and configure port (`1–65535`)
  - **General:** Screen Refresh mode/interval, Candle Limit, Cache Storage (disk usage, orphan cleanup, gap repair), Cache BTC Pair, Show Status

---

## License

This project is licensed under the [MIT License](LICENSE).

Created by **Nima Ramezani** ([@NimawR](https://github.com/NimawR)).
