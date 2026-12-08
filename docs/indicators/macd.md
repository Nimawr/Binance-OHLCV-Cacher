# MACD (Moving Average Convergence Divergence)

## Overview

**MACD** measures momentum and trend strength by comparing two EMAs of closing prices:

- **MACD Line:** `EMA(fast) - EMA(slow)`
- **Signal Line:** `EMA(signal)` of the MACD Line
- **Histogram:** `MACD Line - Signal Line`

### Implementation Details

- **Default Parameters:** `fast=12`, `slow=26`, `signal=9`
- **Minimum Candles Required:** `slow + signal - 1` candles for the scalar `compute_macd` output (`34` candles with default settings; returns `null` when insufficient).
- **Validation:** `fast`, `slow`, and `signal` must be positive integers with `fast < slow`.

---

## Using via MCP Server

### 1. `ohlcv_indicators` (Custom Settings & History)

```json
{
  "name": "ohlcv_indicators",
  "arguments": {
    "symbol": "SOLUSDT",
    "interval": "1h",
    "indicators": {
      "macd": { "fast": 12, "slow": 26, "signal": 9 }
    },
    "history": 4
  }
}
```

Example response (`history: 4`):

```json
{
  "symbol": "SOLUSDT",
  "interval": "1h",
  "market": "futures",
  "btcpair": false,
  "history": 4,
  "status": "ok",
  "candle_count": 300,
  "latest_close": 182.45,
  "indicators": {
    "timestamps": [1700000000000, 1700003600000, 1700007200000, 1700010800000],
    "macd": {
      "macd": [0.42, 0.51, 0.63, 0.78],
      "signal": [0.35, 0.38, 0.43, 0.50],
      "histogram": [0.07, 0.13, 0.20, 0.28]
    }
  }
}
```

> **Tip:** Passing `"history": 5` or `"history": 10` lets an AI agent inspect whether the histogram is expanding/contracting or detect exact signal-line crossovers.

### 2. `ohlcv_get_summary` (Multi-Timeframe)

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "BTCUSDT",
    "intervals": ["15m", "1h", "4h"],
    "indicators": {
      "macd": { "fast": 8, "slow": 21, "signal": 5 }
    }
  }
}
```

---

## Using via Local REST API

### `GET /api/indicators`

Use `macd=1` for default `(12,26,9)` or `macd=fast,slow,signal` for custom settings:

```bash
curl "http://127.0.0.1:8080/api/indicators?symbol=SOLUSDT&interval=1h&macd=12,26,9&history=10"
```

### `GET /api/summary`

```bash
curl "http://127.0.0.1:8080/api/summary?symbol=BTCUSDT&intervals=15m,1h,4h&macd=8,21,5"
```
