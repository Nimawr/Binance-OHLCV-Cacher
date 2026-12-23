# `ohlcv_chart`

Render a clean, pure-dark TradingView-style candlestick chart PNG from local cached candles and return it as a native MCP image (`type: "image"`, `mimeType: "image/png"`) alongside structured metadata for visual technical analysis.

By default, the chart renders **pure price action** (no indicators, no volume) on the USDT pair. Pass optional `indicators`, `volume`, `drawings`, and/or `btcpair` to customize the chart.

- **Endpoint:** `http://127.0.0.1:8080/mcp`

## Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `symbol` | `string` | Unless `symbols` is set | — | Trading pair, base asset, or macro index |
| `symbols` | `array` | No | — | Compare 2–4 distinct symbols in one PNG. Overrides `symbol`. With multiple timeframes, each row represents one symbol. See the [grid example](#multi-symbol-grid). |
| `interval` | `string` | No | First saved interval or `"1h"` | Single candlestick timeframe (`15m`, `1h`, `4h`, `1d`, etc.) |
| `intervals` | `array` | No | *(none)* | List of 2–4 timeframes to render in one multi-timeframe grid image (e.g. `["4h", "1h", "15m"]` or `["4h", "1h", "15m", "5m"]`) |
| `exchange` | `string` | No | Auto-detected | `"binance"` or `"cryptocap"` (auto-detected from symbol when omitted) |
| `market` | `string` | No | Saved market / Auto | `"futures"` or `"spot"` for Binance; `"macro"` for CRYPTOCAP |
| `start_time` | `string` or `integer` | No | Unbounded | Earliest candle opening time, inclusive (range mode ignores `limit`; cannot be combined with `as_of`) |
| `end_time` | `string` or `integer` | No | Unbounded | Latest candle opening time, inclusive (range mode ignores `limit`; cannot be combined with `as_of`) |
| `as_of` | `string` or `integer` | No | Live | Point-in-time replay cutoff (ISO-8601 date/datetime or Unix s/ms). Cannot be combined with `start_time` or `end_time`; returns trailing `limit` candles (default `100`) across all `intervals`, ratios, indicators, and `drawings`, reconstructs unclosed HTF bars from cached `1m` candles, and never triggers live fetches |
| `closed_only` | `boolean` | No | `false` | Plot and compute indicators using only closed candles |
| `limit` | `integer` | No | `100` | Number of candles to plot (`10–300`) |
| `usdtpair` | `boolean` | No | `true` | Include the `coin/USDT` chart panel |
| `btcpair` | `boolean` | No | `false` | Include the `coin/BTC` ratio chart panel (`usdtpair: false, btcpair: true` for BTC only; both `true` for side-by-side) |
| `indicators` | `array \| object` | No | *(none)* | Optional overlays & sub-panes: list (`["ema20", "rsi14"]`), config object, or per-timeframe map (`{"4h": ["ema50"], "15m": ["ema9", "rsi14"]}`) |
| `volume` | `boolean` | No | `false` | Draw translucent volume histogram bars at the bottom of the price pane |
| `drawings` | `array` | No | *(none)* | Unified list of drawing overlays (`level`, `trendline`, `box`, `positionbox`, `fib`). In a multi-symbol grid, use `"symbol"` to select one or more symbols. Add optional `"interval"` and/or `"pair": "usdt"\|"btc"` to target a specific panel |
| `right_offset` | `integer` | No | Auto (`2–5`) | Empty candle slots to leave on the right side of the latest candle (`0–50`) |
| `width` | `integer` | No | `1280` | Panel width in pixels (`640–1920`). Doubled (`2 * width + 4`) when both pairs are enabled |
| `height` | `integer` | No | `720` | Main candlestick height in pixels (`360–1080`). Each active sub-pane (`RSI`/`MACD`) adds `170px` |

The response reports `status: "partial"` when it renders some requested panels and `status: "unavailable"` when it cannot render any panel. `unavailable_panels` contains the `interval`, `pair`, `status`, and `reason` for each skipped panel. An unavailable response contains JSON only. Available panels include `data_quality`. The server attempts [cache gap repair](ohlcv_get.md#time-range) before rendering. Dashed vertical dividers mark remaining gaps, and indicator overlays only use the contiguous tail after the last gap.

## Drawing Types (`drawings`)

Each item in `drawings` specifies a `type`:

- **`level`:** `{"type": "level", "price": 48200, "label": "RES", "color": "red", "style": "dashed"}`
- **`trendline`:** `{"type": "trendline", "start": -40, "start_price": 44000, "end": -5, "end_price": 47200, "color": "#00e5ff", "opacity": 0.7, "style": "solid", "extend": "right", "thickness": 2, "label": "UPTREND"}` *(also great for BOS / CHoCH / Swing High segments when `start_price == end_price`)*
- **`box` (Order Block / FVG / Supply-Demand Zone):** `{"type": "box", "start": -45, "end": -10, "extend_right": true, "top": 46500, "bottom": 45800, "color": "green", "opacity": 0.14, "border": "solid", "border_opacity": 0.45, "label": "OB"}`
- **`positionbox`:** `{"type": "positionbox", "entry": 47450, "sl": 46300, "target": 49400, "start": -2, "bars": 18}` *(auto-detects Long/Short from `target` vs `entry`, or pass `"side": "long"|"short"`)*
- **`fib`:** `{"type": "fib", "start": -85, "start_price": 40797, "end": -41, "end_price": 48750, "levels": [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1], "extend_right": true, "opacity": 0.07}` *(set `"opacity": 0` for lines only)*

## Multi-symbol grid

To compare USDT dominance, altcoin market cap, and Bitcoin dominance, use the following arguments with `ohlcv_chart`.

```json
{
  "symbols": ["USDT.D", "TOTAL3", "BTC.D"],
  "intervals": ["1h", "15m"],
  "limit": 40
}
```

With all six panels cached, the PNG shows one row per symbol, with hourly candles on the left and 15-minute candles on the right. Missing panels are listed in `unavailable_panels`. For a single timeframe, replace `intervals` with `"interval": "1h"`.

## Request Example

```json
{
  "name": "ohlcv_chart",
  "arguments": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "limit": 100,
    "indicators": ["ema20", "ema50", "rsi14"],
    "right_offset": 14,
    "drawings": [
      {"type": "level", "price": 48850, "label": "RES", "color": "red"},
      {"type": "trendline", "start": -85, "start_price": 41100, "end": -10, "end_price": 46200, "color": "cyan", "opacity": 0.6, "extend": "right"},
      {"type": "longbox", "entry": 47450, "sl": 46300, "target": 49400, "start": -2, "bars": 14},
      {"type": "fib", "start": -85, "start_price": 40797, "end": -41, "end_price": 48750, "levels": [0.5, 0.618], "opacity": 0}
    ]
  }
}
```
