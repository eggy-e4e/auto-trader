# AutoTrader — Native macOS Perp & Polymarket Widget

A macOS-exclusive, borderless floating trading widget written in SwiftUI backed by a Python execution, risk, and quant engine. Trades **Polymarket** sports markets (paper or live CLOB) and **Hyperliquid** perpetuals (testnet mandates, paper sleeves, mainnet read-only), with per-pair strategy mandates, locked take-profits, and "Taste & Scale" pyramiding.

> **macOS only.** The widget uses native SwiftUI/AppKit (`NSWindow` display-cycle safe resizing, `swiftc` build, launchd process management). **Paper/mock execution is the default.** Live real-money order placement requires explicit opt-in flags.

## Screenshots

| Hyperliquid · Full (380×700) | Hyperliquid · Compact (380×430) |
| --- | --- |
| ![HL Full](docs/screenshots/hl-full.png) | ![HL Compact](docs/screenshots/hl-compact.png) |

| Polymarket · Full | Polymarket · Compact |
| --- | --- |
| ![PM Full](docs/screenshots/pm-full.png) | ![PM Compact](docs/screenshots/pm-compact.png) |

## Features

- **Native floating widget** — always-on-top pin, drag anywhere, borderless rounded card, live refresh from local status snapshots, coin icons with hover tooltips, USDC icons.
- **Two layout densities** — `Full` (budgets, exposure, tabs, detail cards) and `Compact` (balance, free USDC, uPnL, at-risk, dense open/closed trade rows). Persisted across launches and sized safely outside AppKit's layout pass.
- **Kill switch on the LIVE badge** — click once to arm a red `■ STOP?` (auto-disarms after 4 seconds); click again within 4s to confirm. On HL testnet it flattens positions and stops the loop; on Polymarket it cancels open bids and pauses the live bot. Click when stopped to restart.
- **Per-pair Hyperliquid testnet mandates** — independent signal, timeframe, leverage, isolated margin, and stop distance per coin (`donchian`, `ema_cross`, `rsi_mr`, `bollinger_mr`, `macd_cross`, `vol_breakout`, `ema_state`).
- **Locked maker TP + exchange SL** — native reduce-only `Stop Market` SL and `Take Profit Limit` TP (`triggerPx == limitPx`) on Hyperliquid testnet, re-protected if a leg goes missing. Bracket percentages measured from **entry price**, never mark.
- **Taste & Scale pyramiding** — open a fractional starter ("taste"), add tranches at configured `+R` multiples as price moves your way, and ratchet the stop upward/lowerward without ever loosening (locks a floor on the original entry after add 1 and blended breakeven+ after add 2). Used by the AVAX 15m Donchian mandate.
- **Multi-sleeve shadow lab** — mirrors live mandates and runs parallel strategy styles (trend, scalp, momentum, funding-carry) at zero order risk.
- **Polymarket Option A custody** — CLOB-scoped **session key** for a Deposit Wallet (no withdrawals, revocable anytime). Master EOA key is never stored in `.env` or config and is only entered via hidden terminal prompt for one-time owner actions.

## Safety & custody model

- Defaults are `paper` (Polymarket) and `testnet` (Hyperliquid). The Hyperliquid testnet client refuses mainnet URLs (`assert_testnet_url`).
- Polymarket live loop requires `--confirm LIVE` and a session key. Owner key transfers are restricted to owner-derived wallets (plus optional `PM_SAFE_WALLET`).
- `.env`, local `config.json`, and the entire `data/` directory (keys, databases, caches, logs, research reports) are excluded from git by `.gitignore`.
- Keys on macOS: store them in files with mode `0600` or `.env` with `chmod 600` (Keychain-backed in-widget Settings onboarding is on the active roadmap below).

## Requirements

- macOS 14 (Sonoma) or newer, with Xcode Command Line Tools (`xcode-select --install`).
- Python **3.11+** (developed and tested on Python 3.12 arm64).
- An internet connection for public market data; testnet account funding for Hyperliquid testnet orders (free mock USDC drip).

## Quick start

```bash
git clone https://github.com/eggy-e4e/auto-trader.git
cd auto-trader

# 1. Python environment (use python3.12 if you have it)
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e .

# 2. Local config (gitignored; never overwrites if you already have one)
[ -f config.json ] || cp config.example.json config.json
mkdir -p data

# 3. Run unit tests (75 tests, offline)
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -q

# 4. Build and open the native widget
./scripts/build_widget.sh
open native-widget/AutoTraderWidget.app
```

If you move the `.app` somewhere else outside the repo, set `AUTOTRADER_HOME=/path/to/auto-trader` in the environment (or `defaults write com.autotrader.widget autotrader_project_root -string /path/to/auto-trader`) so the widget can find `.venv/bin/python` and `src/autotrader`.

### Running the loops

The widget itself is a control and status surface — it calls the Python CLI (`python -m autotrader ...`) for actions and snapshots, while trading loops run in their own processes:

```bash
# Hyperliquid TESTNET loop (mock money; per-coin mandates + Taste & Scale + shadow sleeves)
PYTHONPATH=src .venv/bin/python -m autotrader.live_hl_testnet

# Polymarket paper loop (no real money)
./run_paper.sh

# Polymarket LIVE loop (REAL MONEY — read Security section first)
python -m autotrader pm-session-keygen          # creates CLOB session key in .env (chmod 600)
# Authorize the printed session public address on your Deposit Wallet via owner flow:
PYTHONPATH=src .venv/bin/python -m autotrader pm-owner authorize   # hidden prompts; signs on-chain CLOB authorization
PYTHONPATH=src .venv/bin/python -m autotrader pm-preflight          # verify session key, balance & approvals
./run_live_pm.sh                                # runs pm-live-loop with --confirm LIVE
```

Hyperliquid testnet agent key authorization (testnet-only, uses hidden prompt, writes `data/hl_testnet_agent.json` with `0600`):

```bash
PYTHONPATH=src .venv/bin/python -m autotrader.hl_testnet_authorize
```

## Configuration (`config.json`)

`config.json` is gitignored; `config.example.json` is the template. `autotrader.config.load_config()` also honors `AUTOTRADER_CONFIG` (custom path) and falls back to `config.example.json` when `config.json` is missing.

| Section | What it controls |
| --- | --- |
| `polymarket` | `mode` (`paper`), bankroll and exposure caps, price band, edge threshold, per-match cap, daily loss limit, drawdown halt, fills/day (`live_max_orders_per_day`) and orders/week ceilings, sell take-profit parameters. `tennis_csv_dir` points to optional historical ATP CSVs (`data/tennis_cache` by default). |
| `hyperliquid` | Paper HL perp config and public API URL (`https://api.hyperliquid.xyz` — read-only market data in paper mode). |
| `hyperliquid_testnet` | Testnet loop risk envelope (`isolated` margin, leverage caps, min stop bps, maker TP flag, poll interval) plus `mandates` per coin and `shadow_sleeves` list. |
| `mandates.<COIN>.pyramid` | Optional Taste & Scale block: `starter_frac` (e.g. `0.5`), `add_r` (e.g. `[0.6, 1.4]`), `add_mult` (tranche sizes relative to starter, e.g. `[1.0, 0.7]`), `max_adds`. |

Useful environment variables: `AUTOTRADER_HOME` (project root for the widget), `AUTOTRADER_CONFIG`, `AUTOTRADER_DATA_DIR`, `HL_MASTER_ADDRESS` (default public address for `wallet-balance` and testnet agent check), `PM_SAFE_WALLET` / `PM_OWNER_ADDRESS` (optional owner-admin defaults).

## Project layout

```
src/autotrader/            Core engine: live_pm, live_hl_testnet, hl_portfolio, risk, polymarket client,
                           backtest_hl, hl_shadow_lab, hl_status (widget snapshot builder), storage (SQLite)
native-widget/             SwiftUI widget source (AutoTraderWidget.swift)
scripts/                   build_widget.sh and quant/backtest research scripts
tests/                     Offline unit tests (signals, brackets, risk guards, owner transfer guards)
config.example.json        Sanitized default configuration
```

## Honest limitations & risk disclaimer

- **This software can lose money.** Sports prediction markets and leveraged perpetuals are high-risk. There is no guarantee of edge, profit, or fill quality.
- Backtests and testnet fills diverge from live mainnet execution (maker queue position, spread, slippage, latency, funding). Quant results reported during development have been sensitive to implementation bugs; treat all backtests as hypotheses to falsify, not promises.
- Hyperliquid **mainnet** real-money trading is not enabled by default; HL real-order code in this repo targets testnet only.
- Polymarket availability depends on jurisdiction. You must comply with your local laws and Polymarket's terms of service and geographic eligibility rules (this tool does not include or endorse bypassing geo-restrictions).
- Not financial advice. Independent project, not affiliated with Polymarket, Hyperliquid, or any sports league.

## Roadmap (active development)

1. **macOS Keychain + in-widget Settings onboarding** — masked `SecureField` inputs per venue saved to macOS Keychain (never plaintext `.env`), plus a double-clickable `Setup.command`.
2. **Multi-DEX perpetual adapters (paper/testnet first)** — unified `VenueAdapter` interface and paper sleeves for **dYdX Chain**, **Aster**, and **Lighter**, plus an adapter SDK guide for adding GMX, Aevo, Drift, and others. Live real-money orders per venue stay disabled behind explicit opt-in until verified.

## License

MIT — see [LICENSE](LICENSE).
