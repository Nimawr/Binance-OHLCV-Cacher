# SMA (Simple Moving Average)

## Overview

The **Simple Moving Average (SMA)** calculates the unweighted arithmetic mean of closing prices over the last `period` candles. It is widely used to identify major support/resistance levels and long-term trend direction (e.g., `SMA(50)` / `SMA(200)` Golden & Death Crosses).

### Implementation Details

- **Default Periods:** `sma20`, `sma50`, `sma200`
- **Minimum Candles Required:** `period` candles (returns `null` when insufficient data).
- **Custom Period Range:** `1` to `1000`.

---

## Using via MCP Server

### 1. `ohlcv_indicators` (Custom Periods & History)

```json
{
  "name": "ohlcv_indicators",
  "arguments": {
    "symbol": "BTCUSDT",
    "interval": "4h",
    "indicators": {
      "sma": [20, 50, 200]
    },
    "history": 3
  }
}
```

Example response (`history: 3`):

```json
{
  "symbol": "BTCUSDT",
  "interval": "4h",
  "market": "futures",
  "btcpair": false,
  "history": 3,
  "status": "ok",
  "candle_count": 300,
  "latest_close": 95420.0,
  "indicators": {
    "timestamps": [1700000000000, 1700014400000, 1700028800000],
    "sma20": [94820.1, 94910.4, 95005.8],
    "sma50": [94110.0, 94155.2, 94201.6],
    "sma200": [91850.3, 91880.7, 91912.4]
  }
}
```

### 2. `ohlcv_get_summary` (Multi-Timeframe)

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "SOLUSDT",
    "intervals": ["1h", "4h", "1d"],
    "indicators": {
      "sma": [50, 200]
    }
  }
}
```

---

## Using via Local REST API

### `GET /api/indicators`

```bash
curl "http://127.0.0.1:8080/api/indicators?symbol=BTCUSDT&interval=4h&sma=50,200&history=5"
```

### `GET /api/summary`

```bash
curl "http://127.0.0.1:8080/api/summary?symbol=BTCUSDT&intervals=1h,4h,1d&indicators=sma50,sma200"
```
