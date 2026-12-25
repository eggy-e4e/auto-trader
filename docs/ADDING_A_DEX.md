# Adding a Perpetual DEX (Adapter SDK)

AutoTrader's multi-DEX sleeves share a single paper engine (`src/autotrader/venue_paper.py`) and a tiny read-only adapter contract (`src/autotrader/venues/base.py`). Any perpetual exchange with a public REST OHLCV endpoint and a public mark/mid-price endpoint can be plugged in without touching strategy code.

## Safety boundary (non-negotiable)

- Adapters in this release are **read-only market-data clients**. They do not hold private keys, sign payloads, or submit orders.
- `venue_paper.py` calls `assert_paper_only(cfg)` on every tick, snapshot, and widget action. Setting `execution_mode` to anything other than `"paper"` raises `PermissionError` — even `testnet-live` is rejected by the shared paper engine.
- Existing real-order paths (Polymarket live, Hyperliquid **testnet** mock orders) live in their own isolated modules with their own hard network guards and are not used by `venue_paper.py`.

## The `VenueAdapter` contract

Subclass `autotrader.venues.base.VenueAdapter` and implement:

| Member | Return shape | Notes |
|---|---|---|
| `venue_id: str` | `"mydex"` | Lowercase identifier used in `config.json` → `perp_venues` and SQLite `venue` column. |
| `display_name: str` | `"MyDEX"` | Human label shown in the widget. |
| `base_url: str` | `"https://api.example.com"` | Default REST base URL (overridable by caller). |
| `default_coins()` | `["BTC", "ETH", ...]` | Fallback coin tickers (bare symbols like `"BTC"`, never venue-specific strings). |
| `_fetch_markets_map()` | `{coin: venue_symbol}` | Override when venue symbols differ (`BTC-USD`, `BTCUSDT`) or need status/quote filtering. Cached 10 min by `markets_map()`. |
| `symbol_for(coin)` | venue symbol / identifier | Used in REST paths and queries. |
| `candles(coin, tf_min, limit=300)` | `{"t","o","h","l","c","v","close_t"}` | **Closed candles only**, ascending by open time, `t`/`close_t` in Unix **milliseconds**, floats. Use `normalize_candles(rows, tf_min, limit=limit)` to enforce this. |
| `mids()` | `{coin: float_mid_price}` | Batch mid or mark prices keyed by bare coin ticker (`"BTC"`). Called once per tick/snapshot, so batch endpoints are strongly preferred. |
| `quote(coin)` (optional) | `{"bid","ask","last"}` | Best bid/ask for spread checks. Default falls back to mid. |

`normalize_candles` accepts an iterable of `(open_time_ms, open, high, low, close, volume)` tuples (strings or numbers), drops any bar whose close time exceeds `now_ms`, deduplicates by open time, sorts ascending, and returns the last `limit` bars.

### Venue quirks to handle inside the adapter
- **dYdX v4 Indexer** (`venues/dydx.py`): `startedAt` is an ISO-8601 string, candles come back newest-first, resolution enum is `1MIN` singular vs `15MINS` plural, and symbols like `SUI-USD` can be `FINAL_SETTLEMENT` — always filter `status == "ACTIVE"`.
- **Aster** (`venues/aster.py`): Binance-style kline arrays with ms timestamps; filter `contractType == "PERPETUAL"`, `status == "TRADING"` **and** `quoteAsset == "USDT"` (multiple USD-like quotes exist). Max kline `limit` is 1500.
- **Lighter** (`venues/lighter.py`): candles are queried by numeric `market_id` (`ETH` is `0`, `BTC` is `1` — never hardcode the mapping; read it from `/api/v1/orderBooks?filter=perp`), `candles` requires `start_timestamp`, `end_timestamp`, `count_back` and caps at 500 bars, zero volumes are omitted (`bar.get("v", 0)`), unauthenticated IP budget is 60 req/min (use batch `orderBookDetails` for `mids()` rather than per-coin book calls), and `/api/v1/prices` returns 403.

## Registering a new venue

1. Create `src/autotrader/venues/mydex.py` implementing `MyDexAdapter`.
2. Add an `elif` branch in `src/autotrader/venues/__init__.py:get_venue`.
3. Add `mydex` to `perp_venues` in `config.example.json` (copy the `dydx` block and set `execution_mode: "paper"`). The loop iterates over all `enabled` venues in `perp_venues` automatically — no engine changes needed.
4. Add offline unit tests with mocked `_get_json` (no live network in unit tests) mirroring `tests/test_venues_paper.py`.
5. Optional: surface the new venue in the widget by adding its id to `venueTabs` in `native-widget/AutoTraderWidget.swift`.

## Examples to adapt for GMX / Aevo / Drift / etc.

- **Orderbook REST venue (GMX v2-style or Aevo):** map symbol names in `_fetch_markets_map`, implement `mids()` from a single batch ticker/price endpoint, and parse OHLCV into `normalize_candles`.
- **Solana venue (Drift / Jupiter Perps):** if candles are only available via a public data API or RPC, fetch candles over HTTPS inside `candles()` and return closed bars via `normalize_candles` — the paper engine remains chain-agnostic.

## Running and verifying

```bash
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-loop --once   # one tick of all venues
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-status        # JSON snapshot for all venues
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-action dydx toggle-off
```
