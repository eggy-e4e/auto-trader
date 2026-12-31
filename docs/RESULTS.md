# Results (honest summary)

This page collects the out-of-sample (OOS) research results and realized paper/live-track record of this repo as of **December 2026**. Nothing here is a promise of future returns, and **none of the perp strategies below is currently trading real mainnet money**.

- Hyperliquid real-order code runs on **testnet only** (mock USDC, hard-guarded by `assert_testnet_url`).
- The multi-DEX sleeves (`dYdX`, `Aster`, `Lighter`) are **paper-only demo adapters, not actively traded**: they are flattened and ship with `enabled: false`.
- Polymarket live trading is **opt-in real money** on the user's own Deposit Wallet with a revocable session key; the numbers below are tiny-sample history, not evidence of an established edge.

---

## 1. Frozen Hyperliquid out-of-sample test (run once, locked specs)

**Bottom line: there is no broad cross-coin edge.** Two isolated single-coin pockets were positive after costs (BTC `ema_state` 4h, ETH `ema_state` 15m), but **neither replicated on the other two coins**, and the standalone `donchian` 1h sleeve lost on the pooled book. Isolated one-coin pockets on a 30-day window are exactly what overfitting looks like.

### Method

- **Locked specs, run once:** the three candidate specs and cost parameters were frozen before evaluation in `src/autotrader/hl_frozen_oos.py` (`LOCKED_SPECS`). The one-shot runner (`src/autotrader/hl_frozen_oos.py`, see also `scripts/run_oos_final.py`) writes its output report with exclusive file creation (`"x"`) so a result file cannot be silently overwritten and re-run until a nicer number appears. No parameter was changed after seeing frozen results.
- **Window:** `2026-11-25T00:00:00Z` → `2026-12-25T05:29:00Z` (**30.228 days**). Pre-Nov-25 bars were used **only** to warm up indicators; all entries and exits were simulated strictly inside `[start_ms, end_ms)`, with end-of-window positions force-closed.
- **Report generated:** `2026-12-29T18:56:02.599Z` (`data/reports/htf_frozen_oos_once_2026-12-29.json`, local gitignored artifact).
- **Locked specs (identical across BTC, ETH, SOL):**
  - `donchian` 1h, `lookback: 20`
  - `ema_state` 4h, `fast: 12, slow: 48`
  - `ema_state` 15m, `fast: 9, slow: 21`
  - All three: fixed stop `150` bps, `tp_rr = 2.0` (2R take-profit), `direction: both` (long and short).
- **Cost model:** taker fee **4.5 bps** on entry and on TP (`entry_mode = taker`, `maker_tp = false`); maker fee 1.5 bps configured but **unused** because every entry and exit paid taker fee; adverse slippage **1.5 bps** on BTC/ETH/SOL (including stop and TP slippage 1.5 bps), IOC price cap 40 bps; real Hyperliquid hourly funding.
- **Sizing / risk per standalone run:** max 1 open position per coin, 10-minute cooldown after a close, risk $1.2/trade, max margin $30, leverage 5x, no cross-coin slot competition. Pooled rows run all three coins sharing at most **3 open positions** (`max_entries_per_bar = 3`).
- **Metric definitions:** `Net PnL` is net USD after fees, slippage, and funding; `Exp/trade` is mean net USD per trade; `Exp (R)` is mean net R-multiple (relative to initial risk); `Sharpe` is daily Sharpe from `compute_sleeve_metrics` (daily net USD aggregated on close date, zero-filled over calendar span, base equity $100 — so Sharpe is scale-independent here).

### Standalone per-coin results (after costs)

| Spec | Coin | Trades | Net PnL (USD) | Exp/trade (USD) | Exp (R) | Daily Sharpe | Win rate |
|---|---|---:|---:|---:|---:|---:|---:|
| `donchian` 1h (20) | BTC | 39 | −$3.3155 | −$0.0850 | −0.0706 | −1.421 | 33.33% |
| `donchian` 1h (20) | ETH | 36 | +$0.5480 | +$0.0152 | +0.0132 | +0.171 | 36.11% |
| `donchian` 1h (20) | SOL | 42 | −$0.0225 | −$0.0005 | +0.0001 | −0.007 | 35.71% |
| `ema_state` 4h (12/48) | BTC | 70 | +$21.7377 | +$0.3105 | +0.2595 | +4.644 | 44.29% |
| `ema_state` 4h (12/48) | ETH | 77 | −$5.5296 | −$0.0718 | −0.0601 | −1.482 | 33.77% |
| `ema_state` 4h (12/48) | SOL | 68 | −$9.8277 | −$0.1445 | −0.1207 | −2.433 | 32.35% |
| `ema_state` 15m (9/21) | BTC | 118 | −$0.8891 | −$0.0075 | −0.0064 | −0.206 | 35.59% |
| `ema_state` 15m (9/21) | ETH | 117 | +$9.8957 | +$0.0846 | +0.0708 | +1.893 | 38.46% |
| `ema_state` 15m (9/21) | SOL | 125 | −$0.5670 | −$0.0045 | −0.0038 | −0.087 | 36.00% |

### Pooled 3-coin portfolio context (max 3 open positions shared)

| Spec | Trades | Net PnL (USD) | Exp/trade (USD) | Daily Sharpe |
|---|---:|---:|---:|---:|
| `donchian` 1h (20) | 117 | −$2.79 | −$0.0238 | −0.413 |
| `ema_state` 4h (12/48) | 215 | +$6.3805 | +$0.0297 | +0.641 |
| `ema_state` 15m (9/21) | 360 | +$8.4396 | +$0.0234 | +0.677 |

The pooled 4h and 15m sums look positive **only because BTC (4h) and ETH (15m) carry them** — the other two coins lose in each of those sleeves. At ~$0.02–0.03 expected per trade on ~$30 margin before tail/execution surprises, that is not a robust cross-coin edge.

### Follow-up (post-freeze, outside the frozen table)

BTC `ema_state` 4h (12/48) was locked for **forward shadow tracking** (`locked_btc_ema_4h` shadow sleeve, $0 real money, no retuning). Forward shadow results are tracked live in the scorecard and are **not** part of the frozen OOS table above. The Funding P90 carry research sleeve is also a forward-looking hypothesis with its own pre-registered evaluation window.

---

## 2. Closed multi-DEX paper trading (paused demo — not a strategy we rely on)

From December 2026 through its pause, the shared paper perp engine ran demonstration sleeves on `dYdX`, `Aster`, and `Lighter` market data. All positions have since been **flattened** (`manual_stop` exits via `venue-paper-action <venue> toggle-off`) and all three venues are now `enabled: false` — no background price or funding polling, **$0 real money ever involved**. Their code and widget themes remain in the app to demonstrate multi-DEX adapter/UI support.

Final closed ledger from local SQLite (`venue_paper_closed`):

| Paper venue | Closed trades | Net PnL after fees & funding (USD) | Recorded `manual_stop` closes | Open positions now |
|---|---:|---:|---:|---:|
| dYdX | 45 | −$20.9271 | 3 | 0 |
| Aster | 48 | −$23.5816 | 4 | 0 |
| Lighter | 52 | −$38.2205 | 3 | 0 |
| **Total** | **145** | **−$82.7292** | **10** | **0** |

Interpretation: **these are losses of a paused demo**, not a strategy this project relies on or recommends. They reflect simulated strategies trading local paper fills on real market prices with simplified fills (below) and **mirrored Hyperliquid funding** rather than native venue funding.

---

## 3. Polymarket numbers (tiny sample — `external_sharp_fair`)

Polymarket's tracked strategy posts post-only GTD maker bids on underdog legs where external bookmaker sharp-fair probability exceeds limit price by `external_min_edge` (2¢), and tracks **CLV (closing line value)** at kickoff: `clv = close_prob - price` (kickoff close probability minus entry/limit price, in probability points; e.g. `+0.01` = +1¢ per share). Code: `src/autotrader/live_pm.py` (`snapshot_kickoff_clv`) and `src/autotrader/live_status.py`.

From local SQLite `live_orders` (read-only snapshot at time of writing):

| Metric | N | Mean | Sum | Range | Positive share |
|---|---:|---:|---:|---:|---:|
| **Filled orders** (`size_matched > 0`, `clv IS NOT NULL`) CLV | 8 | −0.0050 (−0.50¢) | −0.04 | [−0.035, +0.025] | 3/8 (37.5%) |
| **Unfilled canceled/expired quotes** (`size_matched <= 0`) quote CLV | 48 | +0.0026 (+0.26¢) | +0.125 | [−0.035, +0.045] | 34/48 (70.8%) |

- **Live orders with realized `pnl` recorded:** N = **4**, sum = **−$3.07** (read-only wallet reconciliation in the live loop is tracked separately from quoted PnL).
- **Paper Polymarket (`pm_orders`):** 0 rows currently have `clv` or `pnl` recorded (`N = 0`), so there is **no paper Polymarket CLV claim** to report here.

How to read this honestly:

1. **N = 8 filled orders is statistically tiny** — you cannot conclude edge (or lack of edge) from 8 fills at ~$1 sizing.
2. **Unfilled quote CLV (+0.26¢ average, 70.8% positive) is not tradable PnL.** Those quotes did not fill — and adverse selection is precisely the worry: when a quote *does* fill, it may be filling because someone informed hit the bid. In this tiny sample, filled orders actually had **negative** mean CLV (−0.50¢) while unfilled quotes had positive mean CLV (+0.26¢). Whether that gap is adverse selection or small-sample noise requires far more fills to tell.

---

## 4. Known limits of the paper fill model (`venue_paper.py` and shadow sleeves)

Paper PnL in this repo is a **simplified simulation**, not a high-fidelity matching engine. For exact fee, slippage, funding sign conventions, and worked examples across sleeves, see [`docs/COST_MODEL.md`](COST_MODEL.md).

1. **Top-of-book / mid fills without orderbook depth or queue position.** Paper entries fill at mid adjusted by fixed slippage (default `slip_bps` = 2.0 bps in `venue_paper`, plus explicit taker/maker fee rates `taker_fee_bps` = 5.0 bps and `maker_fee_bps` = 2.0 bps per `venue_cfg`). Real orders face spread crossing, partial fills, and queue priority.
2. **Intrabar tie-break assumes the worst (SL first).** If a bar's high and low touch both the stop-loss and take-profit within one bar, the model resolves **stop-loss first**. Real tick order is unknown from OHLC alone.
3. **Fixed-bps slippage ignores volatility and size.** Slippage is a constant basis-point haircut regardless of order size relative to book depth, volatility spikes, or liquidity droughts; liquidation cascades and margin mechanics are only approximated.
4. **Funding is mirrored from Hyperliquid mainnet hourly rates, not native venue funding.** For `dYdX`, `Aster`, and `Lighter`, funding payments were computed from Hyperliquid's hourly funding series because the shared paper engine sources funding uniformly — those venues' real funding rates and timestamps differ. Open positions accrued funding from `open_ts_ms` retroactively when funding accounting was added.
5. **Legacy closed rows have blended fees and zero recorded funding.** Before `fees_paid` and explicit entry/exit fee legs were stored on closed rows, rows were closed with `funding_paid = 0` and a single blended fee rate (`trade_pnl` legacy branch). `perp_scorecard.py` flags these `fees_paid IS NULL` legacy rows and recomputes legacy fees rather than mixing them silently with exact stored fees. Fees on TP exits are charged at maker rate while other exits charge taker — assuming maker TP fills without queue risk.
6. **Backtest/paper divergence from live execution.** Testnet fills and paper fills do not capture real mainnet spread, latency, or maker queue dynamics. The scorecard (`perp_scorecard.py`) restates testnet fills at mainnet reference prices with explicit taker 4.5 bps / maker 1.5 bps / taker slippage 1.5 bps to reduce (not eliminate) this gap.
