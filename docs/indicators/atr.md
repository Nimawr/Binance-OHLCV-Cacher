# ATR (Average True Range)

## Overview

The **Average True Range (ATR)** measures market volatility based on the True Range of each candle (`max(high - low, |high - prev_close|, |low - prev_close|)`).

- **`atr<N>`:** Absolute volatility in quote currency units.
- **`atr_pct`:** Normalized volatility (`atr14 / latest_close * 100`), useful for comparing volatility across coins at different price levels or sizing stop-losses.

### Implementation Details

- **Method:** Wilder's smoothed moving average of True Ranges.
- **Default Period:** `atr14` and `atr_pct`
- **Minimum Candles Required:** `period + 1` candles (`15` candles for `ATR(14)`; returns `null` when insufficient).
- **Custom Period Range:** `1` to `1000`.

---

## Using via MCP Server

### 1. `ohlcv_indicators` (Custom Periods & `atr_pct`)

```json
{
  "name": "ohlcv_indicators",
  "arguments": {
    "symbol": "SOLUSDT",
    "interval": "1h",
    "indicators": {
      "atr": [14],
      "atr_pct": true
    },
    "history": 3
  }
}
```

Example response (`history: 3`):

```json
{
  "symbol": "SOLUSDT",
  "interval": "1h",
  "market": "futures",
  "btcpair": false,
  "history": 3,
  "status": "ok",
  "candle_count": 300,
  "latest_close": 182.45,
  "indicators": {
    "timestamps": [1700000000000, 1700003600000, 1700007200000],
    "atr14": [2.15, 2.24, 2.31],
    "atr_pct": [1.18, 1.23, 1.27]
  }
}
```

### 2. `ohlcv_get_summary` (Multi-Timeframe)

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "BTCUSDT",
    "intervals": ["15m", "1h", "4h"],
    "indicators": ["atr14", "atr_pct"]
  }
}
```

---

## Using via Local REST API

### `GET /api/indicators`

```bash
curl "http://127.0.0.1:8080/api/indicators?symbol=SOLUSDT&interval=1h&atr=14&history=5"
```

### `GET /api/summary`

```bash
curl "http://127.0.0.1:8080/api/summary?symbol=SOLUSDT&intervals=15m,1h,4h&indicators=atr14,atr_pct"
```
