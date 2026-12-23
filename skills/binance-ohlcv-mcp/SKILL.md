---
name: binance-ohlcv-mcp
description: Use the Binance OHLCV Cacher MCP server to analyze cached Binance spot and futures data or CRYPTOCAP indices, compare symbols and timeframes in candlestick charts, inspect candles and indicators, check sync health, and read the saved watchlist.
---

# Binance OHLCV MCP

## Use this MCP for Binance OHLCV requests

When this skill applies, call the connected `binance-ohlcv` MCP tool as the first action that retrieves market data or renders a chart. Tool names below are the server names. Discover the client-exposed name and schema if the client adds a namespace or adapts the arguments. Use `ohlcv_chart` for chart images, `ohlcv_get` for raw candles, and the tools below for summaries and indicators.

An MCP error, missing series, stale cache, or unavailable image is a reason to diagnose the MCP or report the limitation. Do not silently switch to web search, Binance's public API, another connector, the project's REST API, direct cache-file reads, shell scripts, or a separate chart renderer. Use another source or renderer only when the user explicitly requests it. Keep the requested market, symbol, timeframe, and date range when diagnosing or retrying.

- **Tool missing or connection failed** — Check whether the client exposes the server configured at `http://127.0.0.1:8080/mcp` or the configured port. **Settings → Server → MCP Server** enables the server in the TUI. Daemon mode keeps it running after the TUI closes. If the connection remains unavailable, report that the request could not be completed through MCP.
- **Data missing or stale** — Check the requested series with `ohlcv_get` using the requested candle mode. For live Binance requests the server may repair gaps in cached history. Replay requests use cached data only. Report any remaining gaps and the last available candle and its closure status. Use `ohlcv_get_watchlist` for cache discovery and `ohlcv_health` for suspected sync issues. The watchlist's `latest_time_utc` can come from another timeframe or a forming candle. Neither a recent `fetched_at_utc` nor a connected WebSocket establishes candle freshness. Report the cutoff for each requested timeframe and which conclusions need newer data.
- **Preserve the requested timeframe** — Use the MCP candle series for that exact timeframe. Stale data, missing candles, and gaps do not authorize resampling, filling gaps, or stitching candles from a different timeframe into the requested series. For example, if `15m` and `1h` are stale while `5m` is current, report the last cached candle and closure status for `15m` and `1h` separately. Aggregate candles only when the user explicitly requests aggregation, and label the result as derived with its source timeframe.

## Choose a tool

| Need | Tool | Arguments and behavior |
| --- | --- | --- |
| Cached symbols and intervals | `ohlcv_get_watchlist` | Omit `symbol` for the saved watchlist. Include it for `cache_details` by timeframe with candle counts and update times. Read `cached_intervals` and `cached_btc_pair_intervals` for available series. Top-level `intervals` lists configured timeframes. |
| Latest price and indicators across timeframes | `ohlcv_get_summary` | Pass `symbol` and optionally `intervals`. Omit `intervals` to discover cached timeframes. Without date bounds the summary uses a trailing window sized for the indicators (300–1000 candles when available). With bounds it uses the matching range. Check `candle_count` for the number of candles used. `window_change_pct` measures change from the first open to the last close after filtering. |
| Raw candles or a historical range | `ohlcv_get` | Pass `symbol` and `timeframes` as `[{"interval":"1h","limit":100}]` for the latest 1–1000 candles per timeframe. Date bounds override the limit. |
| Indicator values or crossover history | `ohlcv_indicators` | Pass `symbol`, one `interval` and indicators such as `["ema9","ema21","macd"]` or `{"ema":[9,21]}`. Use `history: 1` for latest values or 2–200 for series aligned with `timestamps`. For a crossover, compare successive values. Describe a crossover involving the forming candle as provisional. |
| Candlestick image | `ohlcv_chart` | Use `symbol` for one asset or `symbols` for a comparison. Choose `interval` for one timeframe or `intervals` for 2–4. See [chart layouts and annotations](#return-the-chart-image). |
| Suspected sync or service issue | `ohlcv_health` | Pass `{}`. Inspect WebSocket connection, daemon state, active market, and any `cache_repairs` or `cache_repair_errors`. A healthy service can still have stale or missing candles. |

The MCP watchlist is read-only. For additions or removals, direct the user to the TUI watchlist.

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
- Date bounds (`start_time`, `end_time`) include both endpoints and filter candle opening times. A date alone uses UTC and an end date includes the entire day. For a local day, send midnight and `23:59:59.999` with explicit offsets. With either bound, `ohlcv_get` returns all matching eligible candles regardless of `limit`. Check `matched_count`, `truncated`, first and last opens, and gaps. For `ohlcv_indicators`, `history` still controls the output length. A start bound selects the calculation window from the beginning of the range. Check the returned timestamps.
- For point-in-time replay, use `as_of` on candle, summary, indicator, and chart requests. Keep the same cutoff on follow-ups. Never combine it with date bounds. The server can reconstruct a forming higher-timeframe bar from cached one-minute candles. Use `closed_only: true` to exclude forming bars.
- For the synthetic coin/BTC ratio, pass the coin's USDT symbol with `btcpair: true`. Data tools return both `coin_usdt` and `coin_btc`; select the requested branch. Charts can show just the ratio with `usdtpair: false, btcpair: true`. Check timestamps and quality separately for each pair. The synthetic high and low are derived from the two component candles, and volume comes from the numerator. `BTCUSDT` against itself is `not_applicable`.
- Prefer `structuredContent` when exposed. Otherwise read the JSON text block. Handle tool errors and inspect status at each requested timeframe and pair. `cache_miss` or `unavailable` means the requested series has no available data. `empty_range` means the range query matched no eligible candles in the cached series. `no_closed_candles` means closed-candle filtering left nothing to analyze. Report partial results when available.
- `latest_time_utc`, raw candle timestamps, and indicator `timestamps` are opening times. Label them as such. If reporting a closing time, determine the next Binance candle boundary in UTC, then convert it to the user's timezone. Use the returned candle status and timestamps to describe coverage. The server restarts calculations after the most recent gap. `indicator_candle_count` reports the uninterrupted input length. Indicator history can be shorter than requested, and indicators without enough inputs are `null`. A summary with a gap returns `window_change_pct: null`.

## Return the chart image

For a visual comparison, **call `ohlcv_chart` once for 2–4 distinct symbols** unless separate images are requested. Use `symbols` instead of `symbol`. The list takes precedence and duplicates are removed after normalization. Split larger comparisons into groups of at most four, keeping the same timeframes and cutoff. For exact numerical comparisons, query the appropriate data tool per symbol.

- **Single timeframe** — Set `interval`. With one pair, two symbols sit side by side, three put a wider third panel below the first two, and four form a 2×2 grid.
- **Multiple timeframes** — Set `intervals` in the desired order. With multiple symbols, each row represents a symbol and each column a timeframe for one pair.
- **Pairs** — USDT is the default. With both `usdtpair` and `btcpair` enabled, the USDT and BTC panels sit side by side for each timeframe in the symbol's row. For BTC only use `usdtpair: false, btcpair: true`. Skip BTC ratios for macro indices and BTC itself.
- **Window** — Without date bounds, `limit` selects 10–300 candles per panel (default 100). With either date bound the chart plots the matching range. With `closed_only: true`, the server can still trim the range to its trailing calculation window. Verify coverage before describing a complete range.
- **Indicators** — Default charts show price only. Use `indicators` such as `["ema20","rsi14"]` or a per-timeframe map such as `{"4h":["ema20"],"1h":["rsi14"]}`. Add `volume: true` when requested.

Omit `width` and `height` by default. The server selects the appropriate dimensions for the chart layout, including partial grids. Pass a size argument only when the user specifies that dimension.

The image supports EMA/SMA overlays and at most one RSI and one MACD pane per panel. Use `ohlcv_indicators` for numerical ATR values. Dashed vertical dividers mark gaps in cached candles.

For `layout: "multi_symbol_grid"`, check `status` before reading `charts`. Use normalized keys from `symbols`. For one timeframe, inspect `charts[symbol]`. For multiple timeframes, inspect `charts[symbol].timeframes[interval]`. With both pairs enabled, read the available `coin_usdt` and `coin_btc` entries at that level.

- `ok` — All requested panels are available.
- `partial` — Show the available PNG and report each missing symbol, interval, pair, and reason from `unavailable_panels`. Missing panels can shift positions. Match panels by their labels and metadata.
- `unavailable` — Report the reasons from `unavailable_panels`. There is no image to display.

Present the returned MCP content block with `type: "image"` and `mimeType: "image/png"` through the client's image or attachment support. Read the metadata for the chart's symbol, market, intervals, and pair selection. If the client cannot display the image, report that limitation without dumping base64 or inventing a file path.

For annotations, the MCP server expects `drawings` as an array of objects with a `type` such as `level`, `trendline`, `box`, `positionbox`, or `fib`. If the client blocks object arguments, report the annotation limitation. Derive prices and anchors from the selected candles or the user's inputs. Use candle opening timestamps within the plotted window for time-based anchors since the renderer snaps to the nearest displayed candle. In a comparison, set each drawing's `symbol` to a string or list of symbols. Omitting it applies the drawing across symbols. Use `interval` (string or list) and `pair` (`usdt` or `btc`) to narrow the target. With both pairs shown, drawings default to USDT. Verify that the price scale matches every targeted panel.

## Example tool arguments

Latest completed candles summarized across two timeframes with selected indicators, using `ohlcv_get_summary`.

```json
{"symbol":"BTCUSDT","market":"spot","intervals":["1h","4h"],"closed_only":true,"indicators":["ema20","rsi14"]}
```

Completed 15-minute SOL futures candles for a UTC day, using `ohlcv_get`.

```json
{"symbol":"SOL","market":"futures","timeframes":[{"interval":"15m"}],"start_time":"2026-12-08","end_time":"2026-12-08","closed_only":true}
```

ETH chart against BTC with volume and an EMA, using `ohlcv_chart`.

```json
{"symbol":"ETH","interval":"4h","usdtpair":false,"btcpair":true,"limit":100,"volume":true,"indicators":["ema20"]}
```

BTC spot chart grid with per-timeframe indicators and a user-specified USDT level on the `4h` panel, using `ohlcv_chart`.

```json
{"symbol":"BTCUSDT","market":"spot","intervals":["4h","1h"],"indicators":{"4h":["ema20"],"1h":["rsi14"]},"drawings":[{"type":"level","interval":"4h","pair":"usdt","price":90000,"label":"User level"}]}
```

Compare three CRYPTOCAP indices across two timeframes in one `ohlcv_chart` request.

```json
{"symbols":["USDT.D","TOTAL3","BTC.D"],"intervals":["1h","15m"],"limit":40}
```

Compare four spot pairs on one timeframe with `ohlcv_chart`. The example user-supplied level applies only to ETH.

```json
{"symbols":["BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT"],"market":"spot","interval":"1h","drawings":[{"type":"level","symbol":"ETHUSDT","interval":"1h","pair":"usdt","price":3000,"label":"User level"}]}
```
