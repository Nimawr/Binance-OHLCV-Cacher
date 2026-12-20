# `ohlcv_get_summary`

Summarize latest price, window percentage change, and technical indicators (`RSI`, `EMA`, `SMA`, `MACD`, `ATR`) across multiple timeframes in a single call. Supports filtering or customizing indicator periods via `indicators`, and optional `coin/BTC` via `btcpair`.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `BTCUSDT` or `BTC`) |
| `intervals` | `array` | No | Timeframes with cached candles | Timeframes to summarize. Omit or pass `[]` to discover available timeframes for the requested symbol and market |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"` or `"spot"` for Binance; `"macro"` for CRYPTOCAP |
| `start_time` | `string` or `integer` | No | Unbounded | Earliest candle opening time, inclusive |
| `end_time` | `string` or `integer` | No | Unbounded | Latest candle opening time, inclusive |
| `as_of` | `string` or `integer` | No | Live | Point-in-time replay cutoff (ISO-8601 date/datetime or Unix s/ms). Cannot be combined with `start_time` or `end_time`; reconstructs unclosed HTF bars from cached `1m` candles and never triggers live fetches |
| `closed_only` | `boolean` | No | `false` | Use only closed candles from the cached history |
| `btcpair` | `boolean` | No | `false` | If `true`, include summaries for both `coin_usdt` and `coin_btc` (`not_applicable` for `cryptocap`/`macro`) |
| `indicators` | `array \| object` | No | All defaults | Filter or customize indicators (e.g. `["ema9", "ema21", "macd"]` or `{"ema": [9, 21], "sma": [50], "macd": {"fast": 12, "slow": 26, "signal": 9}}`) |

Each available pair and timeframe reports [data quality](ohlcv_get.md#data-quality) for the window used in the summary and indicator calculations.

The summary uses the trailing cached window (`300` candles by default, up to `1000` for long custom indicator periods; full range when `start_time`/`end_time` is provided). `candle_count` is the number of candles used, and `window_change_pct` measures the change from the first candle's open to the last candle's close.

The server attempts [cache gap repair](ohlcv_get.md#time-range) before building the summary. If a gap remains, `window_change_pct` is `null` and indicators use only the uninterrupted tail. `indicator_candle_count` reports the size of that tail.

Automatic discovery includes cached timeframes outside the watchlist settings. With `btcpair`, it returns the available series at each timeframe. If there are no cached candles, `intervals` is `[]` and `timeframes` is `{}`. An explicit list keeps its request order and returns `status: "cache_miss"` for requested series with no candles.

## Request Example

```json
{
  "name": "ohlcv_get_summary",
  "arguments": {
    "symbol": "ETHUSDT",
    "intervals": ["15m", "1h", "4h"],
    "closed_only": true,
    "indicators": ["ema9", "ema21", "sma200", "rsi14", "macd"]
  }
}
```

## Response Example

```json
{
  "symbol": "ETHUSDT",
  "exchange": "binance",
  "market": "futures",
  "btcpair": false,
  "closed_only": true,
  "intervals": ["15m", "1h", "4h"],
  "timeframes": {
    "15m": {
      "status": "ok",
      "candle_count": 300,
      "latest_close": 3420.5,
      "latest_time_utc": "2026-12-08T06:15:00Z",
      "window_change_pct": 1.842,
      "data_quality": { "status": "continuous", "fetched_at_utc": "2026-12-08T06:31:00Z", "missing_candle_count": 0, "contiguous_tail_count": 300, "latest_candle_closed": true },
      "indicators": {
        "ema9": 3412.4,
        "ema21": 3401.8,
        "sma200": 3340.1,
        "rsi14": 61.3,
        "macd": {
          "macd": 8.42,
          "signal": 6.15,
          "histogram": 2.27
        }
      }
    }
  }
}
```
