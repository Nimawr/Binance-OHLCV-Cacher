---
name: binance-ohlcv-mcp
description: Use the Binance OHLCV Cacher MCP server to analyze cached Binance spot or futures data from chart images, OHLCV candles, or indicators, render charts, inspect cache and sync health, or manage the saved watchlist.
---

# Binance OHLCV MCP

## Use this MCP for Binance OHLCV requests

When this skill applies, call the connected `binance-ohlcv` MCP tool as the first action that retrieves market data or renders a chart. Tool names below are the server names. Discover the client-exposed name and schema if the client adds a namespace or adapts the arguments. Use `ohlcv_chart` for chart images, `ohlcv_get` for raw candles, and the tools below for summaries and indicators.

An MCP error, missing series, stale cache, or unavailable image is a reason to diagnose the MCP or report the limitation. Do not silently switch to web search, Binance's public API, another connector, the project's REST API, direct cache-file reads, shell scripts, or a separate chart renderer. Use another source or renderer only when the user explicitly requests it. Keep the requested market, symbol, timeframe, and date range when diagnosing or retrying.

- **Tool missing or connection failed** — Check whether the client exposes the server configured at `http://127.0.0.1:8081/mcp` or the configured port. **Settings → MCP Server** enables the server in the TUI. Daemon mode keeps it running after the TUI closes. If the connection remains unavailable, report that the request could not be completed through MCP.
- **Data missing or stale** — Check the requested series with `ohlcv_get` using the requested candle mode. The server attempts to fill gaps within cached history with candles from Binance for the same market, symbol, and timeframe. Report any remaining gaps and the last available candle and its closure status. Use `ohlcv_get_watchlist` for cache discovery and `ohlcv_health` for suspected sync issues. The watchlist's `latest_time_utc` can come from another timeframe or a forming candle. Neither a recent `fetched_at_utc` nor a connected WebSocket establishes candle freshness. Report the cutoff for each requested timeframe and which conclusions need newer data.
- **Preserve the requested timeframe** — Use the MCP candle series for that exact timeframe. Stale data, missing candles, and gaps do not authorize resampling, filling gaps, or stitching candles from a different timeframe into the requested series. For example, if `15m` and `1h` are stale while `5m` is current, report the last cached candle and closure status for `15m` and `1h` separately. Aggregate candles only when the user explicitly requests aggregation, and label the result as derived with its source timeframe.

## Choose a tool

| Need | Tool | Arguments and behavior |
| --- | --- | --- |
| Cached symbols and intervals | `ohlcv_get_watchlist` | Omit `symbol` for the saved watchlist. Include it for `cache_details` by timeframe with candle counts and update times. Read `cached_intervals` and `cached_btc_pair_intervals` for available series. Top-level `intervals` lists configured timeframes. |
| Latest price and indicators across timeframes | `ohlcv_get_summary` | Pass `symbol` and optionally `intervals`. Omit `intervals` to discover cached timeframes. The summary uses the available cached history for each pair and timeframe. Check `candle_count` for the number of candles used. `window_change_pct` measures change from the first open to the last close after filtering. |
| Raw candles or a historical range | `ohlcv_get` | Pass `timeframes` as `[{"interval":"1h","limit":100}]` with a limit of 1–1000 per timeframe. Add `start_time` and `end_time` as needed. |
| Indicator values or crossover history | `ohlcv_indicators` | Pass `symbol`, one `interval` and indicators such as `["ema9","ema21","macd"]` or `{"ema":[9,21]}`. Use `history: 1` for latest values or 2–200 for series aligned with `timestamps`. For a crossover, compare successive values. Describe a crossover involving the forming candle as provisional. |
| Candlestick image | `ohlcv_chart` | Pass `symbol` and `interval`, or `intervals` with 2–4 timeframes. Use `limit` (10–300), `volume`, or `indicators` where relevant. Use the native `image/png` block and read the structured metadata. |
| Suspected sync or service issue | `ohlcv_health` | Pass `{}`. Inspect WebSocket connection, daemon state, active market, and any `cache_repairs` or `cache_repair_errors`. A healthy service can still have stale or missing candles. |
| Add or remove saved symbols | `ohlcv_manage_watchlist` | Pass `action` (`add` or `remove`) and a nonempty `symbols` array. Follow the mutation rules below. |

Use the tool that answers the request directly. Check the watchlist for discovery or targeted diagnostics. A symbol absent from the saved watchlist may still have cached data, so try the requested read directly.

## Choose how to analyze

Follow the user's requested analysis mode. When they leave the mode open, choose the evidence that fits the question. Each mode can answer a request on its own.

- **Visual analysis** — Call `ohlcv_chart` and inspect the returned PNG if the client exposes the image to you. Use the visible candles and overlays to describe price structure, swing points, approximate support and resistance zones, or visible volume behavior. Label prices read from the image as approximate. If the client exposes only metadata, say that visual inspection is unavailable. For a visual-only request, stop at that limitation. When the user leaves the mode open, numerical analysis can still answer the question using the MCP data tools.
- **Numerical analysis** — Use `ohlcv_get` for exact OHLCV prices, timestamps, and custom date ranges, `ohlcv_get_summary` for a compact comparison across timeframes, and `ohlcv_indicators` for indicator history or crossover checks. Include the forming candle in current analysis. Label observations involving it as provisional. If the user asks for confirmed signals or closed candles only, use `closed_only: true`.
- **Combined analysis** — Inspect the chart for context, then verify specific levels, dates, or signals with the appropriate data tool. Pass the resolved market explicitly on follow-up calls and keep the same symbol, timeframe, and pair. Compare overlapping windows. Use the candle timestamps and closure status to verify whether an unfinished candle explains a difference. Even at the same timestamp, indicator values can differ because the chart, summary, and indicator tools use different input windows.

Distinguish observations from interpretations in the answer. Identify the market, pair, timeframe, and relevant time window. Report which evidence was unavailable when it limits the conclusion.

## Interpret the result

- Accept a base symbol such as `SOL`, its USDT pair `SOLUSDT`, or a CRYPTOCAP macro index such as `BTC.D`, `USDT.D`, `TOTAL`, `TOTAL2`, `TOTAL3`. Pass `exchange` (`"binance"` or `"cryptocap"`) and/or `market` (`"spot"`, `"futures"`, or `"macro"`) when specified; macro symbols are auto-detected otherwise. Ratio pairs (`btcpair: true`) are `not_applicable` for `cryptocap`/`macro`.
- Leave `closed_only` unset or false by default for candles, indicators, summaries, and charts. The latest forming candle is part of the analysis when cached. Use `data_quality.latest_candle_closed` to label the latest candle. Set `closed_only: true` when the user asks for completed candles or confirmed signals.
- Raw rows are `[t,o,h,l,c,v]`, meaning opening timestamp in Unix milliseconds, open, high, low, close, and volume. Read `timeframes[interval].data.candles` for USDT by default. With `btcpair: true`, read `timeframes[interval].coin_usdt.data.candles` and `timeframes[interval].coin_btc.data.candles` for available pairs. Check each entry's status before accessing its data.
- Range bounds (`start_time`, `end_time`) are inclusive and filter opening times across `ohlcv_get`, `ohlcv_indicators`, `ohlcv_get_summary`, and `ohlcv_chart`. A date-only bound uses UTC, and an end date includes the entire UTC day. For a complete day in another time zone, send the local midnight and `23:59:59.999` with explicit offsets. When `start_time` is provided, `limit` takes the **first** `limit` matching candles starting at or after `start_time`; otherwise it takes the latest matching candles. Check `matched_count`, `truncated`, the expected first and last candle opens, and gaps before claiming full coverage.
- For the synthetic coin/BTC ratio, pass the coin's USDT symbol with `btcpair: true`. Data tools return both `coin_usdt` and `coin_btc`; select the requested branch. Charts can show just the ratio with `usdtpair: false, btcpair: true`. Check timestamps and quality separately for each pair. The synthetic high and low are derived from the two component candles, and volume comes from the numerator. `BTCUSDT` against itself is `not_applicable`.
- Prefer `structuredContent` when exposed. Otherwise read the JSON text block. Handle tool errors and inspect status at each requested timeframe and pair. `cache_miss` or `unavailable` means the requested series has no available data. `empty_range` means the range query matched no eligible candles in the cached series. `no_closed_candles` means closed-candle filtering left nothing to analyze. Report partial results when available.
- `latest_time_utc`, raw candle timestamps, and indicator `timestamps` are opening times. Label them as such. If reporting a closing time, determine the next Binance candle boundary in UTC, then convert it to the user's timezone. Use the returned candle status and timestamps to describe coverage. The server restarts calculations after the most recent gap. `indicator_candle_count` reports the uninterrupted input length. Indicator history can be shorter than requested, and indicators without enough inputs are `null`. A summary with a gap returns `window_change_pct: null`.

## Return the chart image

Call `ohlcv_chart` for a plain or annotated chart. The default is a USDT candlestick chart without indicators or volume. Set `usdtpair: true, btcpair: true` for both pairs side by side. Use `indicators` such as `["ema20","rsi14"]` or a per-timeframe map such as `{"4h":["ema20"],"1h":["rsi14"]}`. Add `volume: true` when requested.

Omit `width` and `height` by default. The server selects the appropriate dimensions for the chart layout, including partial grids. Pass a size argument only when the user specifies that dimension.

The image supports EMA/SMA overlays and at most one RSI and one MACD pane per panel. Use `ohlcv_indicators` for numerical ATR values. Read `status` and `unavailable_panels` on the chart response. A partial result contains a PNG of the available panels and the interval, pair, and reason for each skipped panel. An unavailable result contains those details without a PNG. Dashed vertical dividers in the chart mark gaps in cached candles.

Present the returned MCP content block with `type: "image"` and `mimeType: "image/png"` through the client's image or attachment support. Read the metadata for the chart's symbol, market, intervals, and pair selection. If the client cannot display the image, report that limitation without dumping base64 or inventing a file path. When `start_time` and `end_time` are provided to `ohlcv_chart`, it plots the matching cached range (taking the first `limit` candles when `start_time` is set).

For annotations, the MCP server expects `drawings` as an array of objects with a `type` such as `level`, `trendline`, `box`, `positionbox`, or `fib`. If the client blocks object arguments, report the annotation limitation. Derive prices and anchors from the selected candles or the user's inputs. Use candle opening timestamps within the plotted window for time-based anchors since the renderer snaps to the nearest displayed candle. Set `interval` and `pair` (`usdt` or `btc`) when a drawing belongs to one panel. Match the annotation data to the chart's market, interval, and pair.

## Change the watchlist only on request

Call `ohlcv_manage_watchlist` for a user-requested add or remove. When adding symbols, pass `validate: true` if you want Binance symbol verification before saving, and report any returned `invalid_symbols`. Remove with `delete_cache: false` by default. Set `delete_cache: true` only when deletion is explicitly authorized, and use the authorized market scope. `market` scopes cache deletion (defaults to `all`) or validation when `validate: true`, and does not scope watchlist membership. Report the returned `changed` list and, for deletion, `deleted_cache_paths`. Adding a symbol updates the saved list. Check for actual cached candles if the user also needs data.

## Example tool arguments

Latest completed candles summarized across two timeframes with selected indicators, using `ohlcv_get_summary`.

```json
{"symbol":"BTCUSDT","market":"spot","intervals":["1h","4h"],"closed_only":true,"indicators":["ema20","rsi14"]}
```

Completed 15-minute SOL futures candles for a UTC day, using `ohlcv_get`.

```json
{"symbol":"SOL","market":"futures","timeframes":[{"interval":"15m","limit":96}],"start_time":"2026-12-08","end_time":"2026-12-08","closed_only":true}
```

ETH chart against BTC with volume and an EMA, using `ohlcv_chart`.

```json
{"symbol":"ETH","interval":"4h","usdtpair":false,"btcpair":true,"limit":100,"volume":true,"indicators":["ema20"]}
```

BTC spot chart grid with per-timeframe indicators and a user-specified USDT level on the `4h` panel, using `ohlcv_chart`.

```json
{"symbol":"BTCUSDT","market":"spot","intervals":["4h","1h"],"indicators":{"4h":["ema20"],"1h":["rsi14"]},"drawings":[{"type":"level","interval":"4h","pair":"usdt","price":90000,"label":"User level"}]}
```
