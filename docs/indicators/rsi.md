# RSI (Relative Strength Index)

## Overview

The **Relative Strength Index (RSI)** is a momentum oscillator ranging from `0` to `100` that measures the speed and magnitude of recent price changes. Common reference thresholds are `70` (overbought) and `30` (oversold).

### Implementation Details

- **Method:** Wilder's smoothed moving average of gains and losses.
- **Default Period:** `rsi14`
- **Minimum Candles Required:** `period + 1` candles (`15` candles for `RSI(14)`; returns `null` when insufficient).
- **Custom Period Range:** `1` to `1000`.

---

## Using via MCP Server

### 1. `ohlcv_indicators` (Custom Periods & History)

```json
{
  "name": "ohlcv_indicators",
  "arguments": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "indicators": {
      "rsi": [7, 14]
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
    "rsi7": [58.4, 61.2, 64.9, 62.1, 66.8],
    "rsi14": [54.1, 55.6, 57.3, 56.8, 58.9]
  }
}
```

### 2. `ohlcv_get_summary` (Multi-Timeframe)

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "ETHUSDT",
    "intervals": ["15m", "1h", "4h", "1d"],
    "indicators": ["rsi14"]
  }
}
```

---

## Using via Local REST API

### `GET /api/indicators`

```bash
curl "http://127.0.0.1:8080/api/indicators?symbol=BTCUSDT&interval=1h&rsi=7,14&history=5"
```

### `GET /api/summary`

```bash
curl "http://127.0.0.1:8080/api/summary?symbol=BTCUSDT&intervals=15m,1h,4h&indicators=rsi14"
```
