# `ohlcv_get`

Fetch cached OHLCV candlestick data for a Binance symbol across one or more timeframes, each with its own candle limit, in compact `[t, o, h, l, c, v]` array format to minimize token usage. Optionally include synthetic `coin/BTC` ratio candles via `btcpair`.

- **Endpoint:** `http://127.0.0.1:8081/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Yes | — | Trading pair or base asset (e.g. `SOLUSDT` or `SOL`) |
| `timeframes` | `array` | No | `[{"interval": "1h", "limit": 100}]` | List of `{"interval": string, "limit": int (1–1000)}` objects |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"` or `"spot"` for Binance; `"macro"` for CRYPTOCAP |
| `start_time` | `string` or `integer` | No | Unbounded | Earliest candle opening time, inclusive |
| `end_time` | `string` or `integer` | No | Unbounded | Latest candle opening time, inclusive |
| `as_of` | `string` or `integer` | No | Live | Point-in-time replay cutoff (ISO-8601 date/datetime or Unix s/ms). Cannot be combined with `start_time` or `end_time`; returns trailing `limit` candles (default `100`), reconstructs unclosed HTF bars from cached `1m` candles, and never triggers live fetches |
| `closed_only` | `boolean` | No | `false` | Return only closed candles. Each timeframe limit applies after filtering |
| `btcpair` | `boolean` | No | `false` | If `true`, return both `coin_usdt` and `coin_btc` (`coin/BTCUSDT` ratio; `not_applicable` for `cryptocap`/`macro`) |

## Time range

Both bounds are optional and accept ISO-8601 dates (`YYYY-MM-DD`), datetimes with optional offsets, or Unix timestamps in seconds or milliseconds. Dates and datetimes without a time zone use UTC. A date-only start begins at `00:00 UTC`, and a date-only end includes the entire UTC day.

The bounds apply to candle opening times in all requested timeframes and pairs. When `start_time` and/or `end_time` is provided (range mode), **all** matching candles in the range are returned and `limit` is ignored. `as_of` (replay mode) cannot be combined with `start_time` or `end_time` and returns the trailing `limit` candles (default `100`). A range with no matching cached candles returns `empty_range`. An absent series returns `cache_miss`.

Each timeframe and pair reports `matched_count` after the date and closed-candle filters, before applying `limit`. `truncated` is `true` when `limit` cuts the number of candles returned.

## Compact Candle Format

Each timeframe returns:
- `columns`: `["t", "o", "h", "l", "c", "v"]` (`timestamp_ms`, `open`, `high`, `low`, `close`, `volume`)
- `candles`: Array of 6-element arrays `[t, o, h, l, c, v]`

## Data quality

Each available timeframe (and each pair when `btcpair` is enabled) includes `data_quality` for the returned candle window.

- `status` is `continuous`, `gapped`, or `empty`. The outer `status: "ok"` indicates a successful query.
- `fetched_at_utc` is the last cache update time recorded in that series.
- `missing_candle_count` counts missing candles between the first and last selected candles.
- `gaps` lists missing ranges by their inclusive `start_time_ms` and `end_time_ms` candle opens and `missing_count`.
- `contiguous_tail_count` counts consecutive candles from the end of the selected window back to its most recent gap.
- `latest_candle_closed` describes the last selected candle.

If a cached series contains no closed candles and `closed_only` is enabled, the entry returns `status: "no_closed_candles"` with empty-window quality information.

## Request Example

```json
{
  "name": "ohlcv_get",
  "arguments": {
    "symbol": "SOL",
    "start_time": "2023-11-14T22:13:20Z",
    "end_time": "2023-11-15",
    "timeframes": [
      { "interval": "1h", "limit": 3 },
      { "interval": "4h", "limit": 2 }
    ],
    "btcpair": true,
    "closed_only": true
  }
}
```

## Response Example

```json
{
  "symbol": "SOLUSDT",
  "exchange": "binance",
  "market": "futures",
  "btcpair": true,
  "closed_only": true,
  "timeframes": {
    "1h": {
      "coin_usdt": {
        "status": "ok",
        "limit": 3,
        "matched_count": 3,
        "truncated": false,
        "data_quality": { "status": "continuous", "fetched_at_utc": "2023-11-15T02:30:00Z", "missing_candle_count": 0, "contiguous_tail_count": 3, "latest_candle_closed": true },
        "data": {
          "meta": { "symbol": "SOLUSDT", "interval": "1h", "market": "futures" },
          "columns": ["t", "o", "h", "l", "c", "v"],
          "candles": [
            [1700000000000, 180.1, 181.5, 179.8, 181.2, 12450.0],
            [1700003600000, 181.2, 182.9, 180.9, 182.4, 15100.0],
            [1700007200000, 182.4, 183.1, 181.7, 182.9, 9800.0]
          ]
        }
      },
      "coin_btc": {
        "status": "ok",
        "limit": 3,
        "matched_count": 3,
        "truncated": false,
        "data_quality": { "status": "continuous", "fetched_at_utc": "2023-11-15T02:30:00Z", "missing_candle_count": 0, "contiguous_tail_count": 3, "latest_candle_closed": true },
        "data": {
          "meta": { "symbol": "SOLUSDT/BTCUSDT", "synthetic": true, "interval": "1h" },
          "columns": ["t", "o", "h", "l", "c", "v"],
          "candles": [
            [1700000000000, 0.00189, 0.00191, 0.00188, 0.00190, 12450.0],
            [1700003600000, 0.00190, 0.00192, 0.00189, 0.00191, 15100.0],
            [1700007200000, 0.00191, 0.00193, 0.00190, 0.00192, 9800.0]
          ]
        }
      }
    }
  }
}
```
