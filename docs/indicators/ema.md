# EMA (Exponential Moving Average)

## Overview

The **Exponential Moving Average (EMA)** is a trend-following indicator that places greater weight on recent closing prices, reacting faster to price changes than a Simple Moving Average (SMA).

### Implementation Details

- **Seed & Formula:** Seeded with the SMA of the first `period` closes, then updated using smoothing factor `k = 2 / (period + 1)`.
- **Default Periods:** `ema20`, `ema50`, `ema200`
- **Minimum Candles Required:** `period` candles (returns `null` when insufficient data).
- **Custom Period Range:** `1` to `1000`.

---

## Using via MCP Server

### 1. `ohlcv_indicators` (Custom Periods & History)

Request custom EMA periods and trailing history:

```json
{
  "name": "ohlcv_indicators",
  "arguments": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "indicators": {
      "ema": [9, 21, 55, 200]
    },
    "history": 5
  }
}
```

Example response (`history: 5`):

```json
{
  "symbol": "BTCUSDT",
  "interval": "1h",
  "market": "futures",
  "btcpair": false,
  "history": 5,
  "status": "ok",
  "candle_count": 300,
  "latest_close": 95420.0,
  "indicators": {
    "timestamps": [1700000000000, 1700003600000, 1700007200000, 1700010800000, 1700014400000],
    "ema9": [95100.2, 95180.5, 95240.1, 95310.8, 95380.4],
    "ema21": [94950.0, 94995.2, 95040.7, 95090.3, 95140.1],
    "ema55": [94600.4, 94630.1, 94660.9, 94695.0, 94730.2],
    "ema200": [93210.5, 93232.1, 93254.0, 93275.8, 93297.6]
  }
}
```

### 2. `ohlcv_get_summary` (Multi-Timeframe)

Filter or customize EMA periods across multiple timeframes:

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "ETHUSDT",
    "intervals": ["15m", "1h", "4h"],
    "indicators": ["ema9", "ema21", "ema200"]
  }
}
```

---

## Using via Local REST API

### `GET /api/indicators`

```bash
curl "http://127.0.0.1:8080/api/indicators?symbol=BTCUSDT&interval=1h&ema=9,21,55&history=5"
```

### `GET /api/summary`

```bash
curl "http://127.0.0.1:8080/api/summary?symbol=BTCUSDT&intervals=15m,1h,4h&indicators=ema9,ema21,ema200"
```
