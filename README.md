# Binance OHLCV Cacher CLI (v0.1.1)

A **zero-dependency** Python 3 interactive Terminal UI (TUI) and background WebSocket streamer for caching Binance **Spot** and **USD-M Futures** OHLCV (candlestick) data locally as JSON.

Built entirely with the Python standard library—no `pip install`, no external packages required.

---

## Screenshots

![Main Menu](assets/MainMenu.png)

![Watchlist](assets/WatchList.png)

---

## Requirements

- **Python 3.8+** (no third-party packages required)

---

## Quick Start

### Clone the Repository

```bash
git clone https://github.com/Nimawr/Binance-OHLCV-Cacher-CLI.git
cd Binance-OHLCV-Cacher-CLI
```

### Run

**Direct (macOS / Linux / Windows):**
```bash
python3 main.py
```

**macOS / Linux launcher:**
```bash
./ohlcv_cli.command
```

**Windows launcher:**
Double-click `ohlcv_cli.bat` or run it from Command Prompt:
```bat
ohlcv_cli.bat
```

---

## Project Structure

```text
.
├── main.py                        # Main entrypoint
├── ohlcv_cli.command              # macOS / Linux launcher script
├── ohlcv_cli.bat                  # Windows launcher script
└── src/
    └── ohlcv/
        ├── __init__.py
        ├── __main__.py            # Package runner (`python3 -m ohlcv`)
        ├── core/
        │   ├── __init__.py
        │   ├── config.py          # Endpoints, intervals, symbol normalization & time helpers
        │   ├── cache.py           # Local JSON cache, gap detection/backfill & storage cleanup
        │   ├── indicators.py      # Zero-dependency RSI(14), EMA(20/50) & ATR(14) calculations
        │   └── formatters.py      # Output formatting (tables, JSON, CSV)
        ├── network/
        │   ├── __init__.py
        │   ├── rest.py            # Binance Spot/Futures REST klines client & ratio computation
        │   └── websocket.py       # Zero-dependency TLS WebSocket client & background sync manager
        ├── services/
        │   ├── __init__.py
        │   ├── daemon.py          # Background service manager (PID, live status & log)
        │   └── server.py          # Zero-dependency local REST API HTTP server
        └── ui/
            ├── __init__.py
            ├── cli.py             # TUI launcher defaults
            └── tui.py             # Interactive Terminal UI & keyboard navigation
```

---

## Local REST API Endpoints

You can start the local REST API server and configure its port directly inside the TUI under **Settings → Local API**.

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | List available API endpoints |
| `GET` | `/api/health` | Server status, uptime, market, symbols & WebSocket sync state |
| `GET` | `/api/watchlist` | Watchlist symbols, cached timeframes & latest close prices (`?market=futures\|spot`) |
| `GET` | `/api/ohlcv` | Cached OHLCV candles (`?symbol=BTCUSDT&interval=1h&limit=100&vs=&refresh=0`) |
| `GET` | `/api/ohlcv/<SYMBOL>/<INTERVAL>` | Path-style OHLCV lookup (supports `?limit=`, `?vs=`, `?refresh=1`, `?market=`) |
| `GET` | `/api/indicators` | Computed `RSI(14)`, `EMA(20)`, `EMA(50)`, and `ATR(14)` (`?symbol=BTCUSDT&interval=1h`) |
| `GET` | `/api/cache/stats` | Cache file count, disk usage, and orphaned symbols (`?market=futures\|spot`) |
| `POST` | `/api/sync` | Trigger REST sync for watchlist or JSON body `{"symbols": [...], "intervals": [...], "market": "..."}` |

---

## Configuration & Local Cache

- **Cache Directory:** Stored in `data/` in the repository root.
- **Cache Layout:**
  - `data/state.json` — Saved watchlist symbols, TUI settings, `cache_limit`, `api_port`, and `daemon_mode`
  - `data/<market>/<SYMBOL>/<interval>.json` — Cached OHLCV candles (configurable limit: `300`, `500`, `1000`, `Unlimited`, or custom)
  - `data/daemon.pid`, `data/daemon_status.json`, `data/daemon.log` — Background service state, live status, and logs
- **Daemon Mode (`Daemon: ON / OFF`):** Toggle directly from the Main Menu without dropping or restarting active WebSocket/REST API connections. When `ON`, `Exit` closes the TUI while keeping the background service alive and reattaches seamlessly on next launch.
- **Gap Detection & Backfill:** Automatically detects missing candle intervals in cached files and backfills them via REST during sync and WebSocket startup/reconnect.
- **Technical Indicators:** Pure-Python `RSI(14)`, `EMA(20/50)`, and `ATR(14)` displayed in the Coin Overview and Inspect Candles views.
- **Settings Menu:** Organized into three submenus:
  - **Connection:** Connect/Disconnect WebSocket, Auto-Start on Launch, Market (`futures`/`spot`), Timeframes, HTTP Proxy
  - **Local API:** Start/stop local REST API server and configure port (`1–65535`)
  - **General:** Screen Refresh mode/interval, Candle Limit, Cache Storage (disk usage, orphan cleanup, gap repair), Cache BTC Pair, Show Status

---

## License

This project is licensed under the [MIT License](LICENSE).

Created by **Nima Ramezani** ([@NimawR](https://github.com/NimawR)).
