# Cost Model

This document explains how trading fees, adverse slippage, funding payments, and fill prices are modeled across AutoTrader's perp scorecard, multi-DEX paper engine, and locked frozen out-of-sample (OOS) backtests. Every parameter below is traced directly to its source constant.

---

## 1. Maker vs. Taker Fees and Basis-Point Math

Fees are specified in **basis points (bps)**, where `1 bps = 0.01% = 0.0001`:

```text
fee = notional * fee_bps / 10_000
notional = execution_price * size
```

- **Taker leg** (crosses the spread / market or IOC order): pays `taker_fee_bps` and incurs adverse slippage.
- **Maker leg** (resting limit order, such as a take-profit exit): pays `maker_fee_bps` and incurs **0** slippage in the scorecard and `venue_paper` TP exits.

### Parameter comparison across sleeves

These tables are intentionally **separate** because they serve different sleeves and execution paths:

| Parameter | Scorecard restatement (`src/autotrader/perp_scorecard.py`, `COST_MODEL`) | Frozen OOS & walk-forward backtest (`src/autotrader/hl_htf_walkforward.py`, `BACKTEST_COST_MODEL`) | Multi-DEX paper defaults (`src/autotrader/venue_paper.py`, `default_venue_cfg`) |
|---|---:|---:|---:|
| `taker_fee_bps` | `4.5` | `4.5` | `5.0` |
| `maker_fee_bps` | `1.5` | `1.5` *(configured, unused — see below)* | `2.0` |
| Entry slippage | `1.5` bps (taker), `0` (maker) | `1.5` bps (`slip_bps` for BTC, ETH, SOL) | `2.0` bps (`slip_bps`) |
| Stop / non-TP exit slippage | `1.5` bps (taker), `0` (maker) | `1.5` bps (`stop_slip_bps`) | `2.0` bps (`slip_bps`) |
| Take-profit (`take_profit`) exit slippage | `0` if fill is maker, else `1.5` bps | `1.5` bps (`tp_slip_bps`) | `0.0` bps |
| Take-profit (`take_profit`) exit fee | `maker_fee_bps` if maker, else `taker_fee_bps` | `taker_fee_bps` (`entry_mode="taker"`, `maker_tp=False`) | `maker_fee_bps` (`2.0`) |
| IOC price cap | — | `40.0` bps (`ioc_cap_bps`) | — |
| Funding source | Real Hyperliquid mainnet hourly rates | Real Hyperliquid mainnet hourly rates | Real Hyperliquid mainnet hourly rates (mirrored across all venues) |

*Note on `BACKTEST_COST_MODEL`:* `src/autotrader/hl_frozen_oos.py` imports `BACKTEST_COST_MODEL` from `src/autotrader/hl_htf_walkforward.py` and writes `"maker_tp": False, "tp_fee": "taker_fee_bps"` in its report metadata so every entry and exit pays taker fees and 1.5 bps slippage for uniform comparison.

*Note on `venue_paper` legacy rows:* In `trade_pnl(side, size, entry_eff, exit_eff, entry_fee_bps, exit_fee_bps=None)`, new closed rows supply both `entry_fee_bps` (taker) and `exit_fee_bps` (maker on `take_profit`, taker otherwise). Legacy rows with `fees_paid IS NULL` omit `exit_fee_bps`, which triggers the legacy blended formula: `(entry_eff + exit_eff) * size * (entry_fee_bps / 10_000) * 0.5`, with `funding_paid = 0`.

---

## 2. Slippage Direction (BUY vs. SELL, Entry vs. Exit)

Slippage is always applied **adversely** to the trader:

| Side | Leg | Multiplier | Function |
|---|---|---|---|
| `BUY` (long) | Entry (buy) | `px * (1 + slip_bps / 10_000)` | `restated_exec_price(..., is_buy=True, is_maker=False)` / `entry_slip_price("BUY", ...)` |
| `BUY` (long) | Exit (sell) | `px * (1 - slip_bps / 10_000)` | `restated_exec_price(..., is_buy=False, is_maker=False)` / `exit_slip_price("BUY", ...)` |
| `SELL` (short) | Entry (sell) | `px * (1 - slip_bps / 10_000)` | `restated_exec_price(..., is_buy=False, is_maker=False)` / `entry_slip_price("SELL", ...)` |
| `SELL` (short) | Exit (buy) | `px * (1 + slip_bps / 10_000)` | `restated_exec_price(..., is_buy=True, is_maker=False)` / `exit_slip_price("SELL", ...)` |

When `is_maker=True` (scorecard) or `reason == "take_profit"` (`venue_paper._close_row`), slippage is `0.0`.

---

## 3. Mainnet Restatement of Testnet Fills (`perp_scorecard.py`)

Raw Hyperliquid testnet PnL in the database (`closedPnl - testnet fee`, before funding) can differ sharply from realistic mainnet performance because testnet orderbooks are thin, fills occur at skewed testnet prices, and testnet fees/funding do not reflect mainnet conditions.

To make sleeves comparable, `restated_fill_set(...)` reprices every fill in a closed round-trip segment:

1. **Reference price (`ref_px_fn`):** Hyperliquid mainnet 1m open at the fill minute (or Binance USD-M perp 1m open at the same minute when HL 1m history is past retention). If no reference price is available, it falls back to the fill's raw `px` and increments `fallback_refs`.
2. **Execution price:** applies `restated_exec_price(ref, is_buy, is_maker, COST_MODEL)`.
3. **Gross PnL:** computed from signed cash flow across the round trip (`-sum(dq * ep)`), which is exact when the segment returns to flat.
4. **Fees:** computed on each fill's restated notional using `restated_fee_bps(is_maker, COST_MODEL)` (4.5 bps taker, 1.5 bps maker).
5. **Funding:** accrued across real Hyperliquid mainnet hourly funding events (see Section 4).
6. **Net PnL:** `gross_pnl - fees_paid - funding_paid`.

---

## 4. Funding Sign Conventions

Across the scorecard, shadow sleeves, and `venue_paper`, **`funding_paid > 0` is a cost paid by the position** and **`funding_paid < 0` is funding received**:

- **Scorecard (`restated_fill_set`):** for each funding timestamp `ft` strictly in `(open_ms, close_ms]`:
  ```text
  funding_paid += cur_pos * cur_avg * rate
  net_pnl = gross_pnl - fees_paid - funding_paid
  ```
  where `cur_pos` is signed (`+size` for long/BUY, `-size` for short/SELL) and `cur_avg` is the position's average entry cost basis. When `rate > 0`, a long (`cur_pos > 0`) has positive `funding_paid` (pays funding) and a short (`cur_pos < 0`) has negative `funding_paid` (receives funding).
- **Multi-DEX paper (`venue_paper._accrue_open_funding` & `_close_row`):**
  ```text
  sgn = +1.0 if side == "BUY" else -1.0
  funding_paid += sgn * rate * size * entry_price
  pnl = round(pnl_after_fees - funding_paid, 6)
  ```
  Funding is settled up to the last completed hour boundary (`(now_ms // 3_600_000) * 3_600_000`). On fetch failure, `last_funding_ts_ms` does not advance so no hour is skipped.

---

## 5. Worked Numerical Examples ($100 Notional BUY Round-Trip)

All values below were verified directly against `restated_fill_set`, `entry_slip_price`, `exit_slip_price`, and `trade_pnl`.

### Example A — Scorecard restatement (`COST_MODEL`: taker 4.5 bps, maker 1.5 bps, slip 1.5 bps)

Suppose a `BUY` of `size = 1.0` opens as a **taker** and closes as a **maker** at reference price `$100.00` on both legs (ignoring any raw testnet price skew):

- Entry fill (`BUY`, taker): `100.00 * (1 + 1.5 / 10_000) = $100.015`
  - Entry fee: `100.015 * 4.5 / 10_000 = $0.04500675`
- Exit fill (`SELL`, maker): `100.00` (0 slippage)
  - Exit fee: `100.00 * 1.5 / 10_000 = $0.01500000`
- Gross PnL (from slippage alone): `100.00 - 100.015 = -$0.015000`
- Total fees (`fees_paid`): `0.04500675 + 0.01500000 = $0.06000675`
- Net PnL without funding (`net_pnl`): `-$0.015 - $0.06000675 = -$0.07500675`
- With one hourly funding event of `rate = +0.0001` (+1 bps):
  - `funding_paid`: `1.0 * 100.015 * 0.0001 = $0.0100015`
  - `net_pnl`: `-$0.07500675 - $0.0100015 = -$0.08500825`

### Example B — `venue_paper` defaults (taker 5.0 bps, maker 2.0 bps, slip 2.0 bps)

Same `$100.00` `BUY` round-trip with `reason = "take_profit"` (0 exit slippage, maker exit fee):

- `entry_eff = entry_slip_price("BUY", 100.0, 2.0)` → `$100.02`
- `exit_eff = exit_slip_price("BUY", 100.0, 0.0)` → `$100.00`
- `fees`: `100.02 * 5.0 / 10_000 + 100.00 * 2.0 / 10_000 = $0.07001`
- `pnl_before_funding`: `(100.00 - 100.02) - 0.07001 = -$0.09001`

And passing the scorecard's rates (`slip_bps=1.5`, `entry_fee_bps=4.5`, `exit_fee_bps=1.5`) into `venue_paper`:

- `entry_eff = $100.015`, `exit_eff = $100.00`
- `fees = $0.060007`, `pnl_before_funding = -$0.075007` (matches Example A after rounding to 6 decimals).

---

## 6. Known Simplifications

1. **Fixed-bps slippage:** slippage does not scale with order size, volatility spikes, or orderbook depth.
2. **No orderbook queue priority or partial fills:** maker exits (including `take_profit`) are assumed to fill completely once price touches the target, without queue-position risk or partial-fill handling.
3. **Mirrored funding on multi-DEX paper sleeves:** `dYdX`, `Aster`, and `Lighter` paper positions accrue Hyperliquid mainnet hourly funding rates (`default_hl_funding_fetcher`), not each venue's native funding rate or interval.
4. **Intrabar tie-breaking (OHLC backtests/paper):** when one bar touches both SL and TP, stop-loss is resolved first.
5. **Reference-price fallback:** in scorecard restatement, if neither Hyperliquid nor Binance 1m reference candles are available at a fill minute, the raw testnet fill price is used (`fallback_refs` tracks how often this happens).
6. **Legacy paper rows:** closed `venue_paper_closed` rows with `fees_paid IS NULL` use the blended fee fallback and `funding_paid = 0` rather than exact leg-by-leg fees and funding.

For full out-of-sample results and additional fill-model limits, see [`docs/RESULTS.md`](RESULTS.md).
