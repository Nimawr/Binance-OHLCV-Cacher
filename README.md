# Binance OHLCV Cacher CLI (v0.1.0)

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
        ├── cli.py                 # TUI launcher defaults
        ├── tui.py                 # Interactive Terminal UI & keyboard navigation
        ├── config.py              # Endpoints, intervals, symbol normalization & time helpers
        ├── rest.py                # Binance Spot/Futures REST klines client & ratio computation
        ├── websocket.py           # Zero-dependency TLS WebSocket client & background sync manager
        ├── cache.py               # Local JSON cache & watchlist persistence
        └── formatters.py          # Output formatting (tables, JSON, CSV)
```

---

## Configuration & Local Cache

- **Cache Directory:** Stored in `data/` in the repository root.
- **Cache Layout:**
  - `data/state.json` — Saved watchlist symbols and TUI settings
  - `data/<market>/<SYMBOL>/<interval>.json` — Cached OHLCV candles (default limit: `300` candles per timeframe)
- **Settings Menu:** Inside the TUI (`Settings`), you can toggle background WebSocket sync, switch between `futures` and `spot`, customize timeframes, configure UI refresh mode/interval, enable/disable `BTC Pair` (`COIN/BTC`) caching, and set an HTTP/HTTPS proxy.

---

## License

This project is licensed under the [MIT License](LICENSE).

Created by **Nima Ramezani** ([@NimawR](https://github.com/NimawR)).
