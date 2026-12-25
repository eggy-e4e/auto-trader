# AutoTrader — Native macOS Perp & Polymarket Widget

A macOS-exclusive, borderless floating trading widget written in SwiftUI backed by a Python execution, risk, and quant engine. Trades **Polymarket** sports markets (paper or live CLOB) and **Hyperliquid** perpetuals (testnet mandates, paper sleeves, mainnet read-only), and runs real-time simulated perp sleeves across **dYdX Chain**, **Aster**, and **Lighter** — with per-pair strategy mandates, locked take-profits, and "Taste & Scale" pyramiding.

> **macOS only.** The widget uses native SwiftUI/AppKit (`NSWindow` display-cycle safe resizing, `swiftc` build, launchd process management). **Paper/mock execution is the default.** Multi-DEX sleeves (`dYdX`, `Aster`, `Lighter`) are strictly paper-only in this release: real market data in, simulated fills locally, zero real orders.

## Screenshots

| Hyperliquid Testnet · Full (380×700) | Hyperliquid Testnet · Compact (380×430) |
| --- | --- |
| ![HL Full](docs/screenshots/hl-full.png) | ![HL Compact](docs/screenshots/hl-compact.png) |

| Polymarket · Full | Polymarket · Compact |
| --- | --- |
| ![PM Full](docs/screenshots/pm-full.png) | ![PM Compact](docs/screenshots/pm-compact.png) |

| dYdX Chain Paper · Full (real-time public mids) | Lighter Paper · Compact |
| --- | --- |
| ![dYdX Paper Full](docs/screenshots/dydx-paper-full.png) | ![Lighter Paper Compact](docs/screenshots/lighter-paper-compact.png) |

## Features

- **One-step macOS setup** — double-click `Setup.command` (or run `./Setup.command` from a terminal). It checks Xcode CLT and Python ≥3.11, creates `.venv`, installs dependencies, seeds `config.json` and `data/` (`0700`), runs the offline unit tests, compiles the SwiftUI widget, and launches it.
- **In-widget Keychain Settings (gear icon ⚙️)** — open the header gear for a native Settings window with grouped, masked `SecureField` inputs (public addresses use plain `TextField`). Secrets are written straight to **macOS Keychain** (`com.autotrader.keys`) with no unrestricted `-A` flag (ACL limited to `/usr/bin/security` via `-T`, invoked by both the widget and Python so neither triggers ACL prompts; overwrites delete and re-create to strip legacy ACLs) and secrets are piped over **stdin** (never passed in process command-line arguments), never displayed, and verified after writing. The UI only shows source badges and public/fingerprint info. Precedence: explicit process env → Keychain → `.env`. **Master EOA private keys are never accepted.**
- **Multi-DEX perp sub-switcher** — inside the green perp view, switch between `HL Testnet | dYdX | Aster | Lighter`. Each DEX sleeve has its own mock $1,000 equity account, open positions with coin icons, SL/TP and entry-based brackets, uPnL, margin, realized PnL, recent closed trades, and strategy strip. Both `Full` and `Compact` densities are supported.
- **Adapter SDK** — clean `VenueAdapter` interface (`src/autotrader/venues/base.py`) and guide in [`docs/ADDING_A_DEX.md`](docs/ADDING_A_DEX.md) for adding GMX, Aevo, Drift, or any DEX with public candles and mids.
- **Native floating widget** — always-on-top pin, drag anywhere, borderless rounded card, live refresh from local status snapshots, coin icons with hover tooltips, USDC icons. 233 Hyperliquid ticker logos are bundled in `assets/icons/coins/`; any new HL listing not yet bundled is fetched automatically from Hyperliquid (`app.hyperliquid.xyz/coins/<TICKER>.svg`), converted to PNG via macOS QuickLook, cached in `data/coin_icons/`, and falls back to a text monogram if unavailable.
- **Two layout densities** — `Full` (380×700: budgets, exposure, tabs, detail cards) and `Compact` (380×430: balance, free USDC, uPnL, margin, dense open/closed trade rows). Persisted across launches and sized safely outside AppKit's layout pass.
- **Kill switch on the LIVE / PAPER badge** — click once to arm a red `■ STOP?` (auto-disarms after 4 seconds); click again within 4s to confirm. On HL testnet it flattens positions and stops the loop; on Polymarket it cancels open bids and pauses the live bot; on a DEX paper tab (`PAPER` badge) it flattens only that DEX's paper positions and pauses that sleeve without touching any real bot. Click when stopped to restart.
- **Per-pair Hyperliquid testnet mandates** — independent signal, timeframe, leverage, isolated margin, and stop distance per coin (`donchian`, `ema_cross`, `rsi_mr`, `bollinger_mr`, `macd_cross`, `vol_breakout`, `ema_state`).
- **Locked maker TP + exchange SL** — native reduce-only `Stop Market` SL and `Take Profit Limit` TP (`triggerPx == limitPx`) on Hyperliquid testnet, re-protected if a leg goes missing. Bracket percentages measured from **entry price**, never mark.
- **Taste & Scale pyramiding** — open a fractional starter ("taste"), add tranches at configured `+R` multiples as price moves your way, and ratchet the stop upward/lowerward without ever loosening (locks a floor on the original entry after add 1 and blended breakeven+ after add 2). Used by the AVAX 15m Donchian mandate.
- **Multi-sleeve shadow lab** — mirrors live mandates and runs parallel strategy styles (trend, scalp, momentum, funding-carry) at zero order risk.
- **Polymarket Option A custody** — CLOB-scoped **session key** for a Deposit Wallet (no withdrawals, revocable anytime). Master EOA key is never stored in `.env` or config and is only entered via hidden terminal prompt for one-time owner actions.

## Safety & custody model

- Defaults are `paper` (Polymarket) and `testnet` (Hyperliquid). The Hyperliquid testnet client refuses mainnet URLs (`assert_testnet_url`).
- **Multi-DEX paper engine enforces `execution_mode == "paper"`** on every tick, snapshot, and widget action via `assert_paper_only` — setting `"live"` or `"testnet-live"` raises `PermissionError`. Venue adapters are read-only HTTPS clients and never hold keys or sign orders. API keys entered in Settings for dYdX/Aster/Lighter are stored in Keychain for future integrations only and are **not used** by the paper engine.
- Polymarket live loop requires `--confirm LIVE` and a session key. Owner key transfers are restricted to owner-derived wallets (plus optional `PM_SAFE_WALLET`).
- `.env`, local `config.json`, and the entire `data/` directory (keys, databases, caches, logs, research reports) are excluded from git by `.gitignore`.
- Key storage options: macOS Keychain via the widget Settings gear (recommended on macOS), `data/hl_testnet_agent.json` with `0600` for the HL testnet agent, or `.env` with `chmod 600`.

## Requirements

- macOS 14 (Sonoma) or newer, with Xcode Command Line Tools (`xcode-select --install`).
- Python **3.11+** (developed and tested on Python 3.12 arm64).
- An internet connection for public market data; testnet account funding for Hyperliquid testnet orders (free mock USDC drip).

## Quick start

### Option A — Double-click (`Setup.command`)

1. Clone or download this repository on a Mac.
2. In Finder, right-click `Setup.command` → **Open** (macOS Gatekeeper prompt for first run). If Terminal blocks it, run `chmod +x Setup.command` once in Terminal and open it again.
3. Click the gear icon in the widget header to store session/agent keys in macOS Keychain.

### Option B — Terminal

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

# 3. Run unit tests (103 tests, offline)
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

# Multi-DEX PAPER perp loop (dYdX, Aster, Lighter — $0 real money, public market data + simulated fills)
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-loop
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-loop --once     # single tick, useful for testing
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-status          # JSON snapshot for all venues
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-action dydx toggle-off   # flatten & pause dYdX paper sleeve

# Keychain / Settings status (never prints secrets)
PYTHONPATH=src .venv/bin/python -m autotrader key-status

# Polymarket paper loop (no real money)
./run_paper.sh

# Polymarket LIVE loop (REAL MONEY — read Safety & custody model first)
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

If `data/hl_testnet_agent.json` does not exist, `live_hl_testnet` falls back to `HL_AGENT_PRIVATE_KEY` and `HL_MASTER_ADDRESS` from macOS Keychain or `.env` — still hard-guarded to testnet.

## Configuration (`config.json`)

`config.json` is gitignored; `config.example.json` is the template. `autotrader.config.load_config()` also honors `AUTOTRADER_CONFIG` (custom path) and falls back to `config.example.json` when `config.json` is missing.

| Section | What it controls |
| --- | --- |
| `polymarket` | `mode` (`paper`), bankroll and exposure caps, price band, edge threshold, per-match cap, daily loss limit, drawdown halt, fills/day (`live_max_orders_per_day`) and orders/week ceilings, sell take-profit parameters. `tennis_csv_dir` points to optional historical ATP CSVs (`data/tennis_cache` by default). Set `live_strategy` to `"external_sharp_fair"` (or omit/`null` for the legacy Poisson model) to fade crowd/brand bias using external bookmaker sharp fair (`pm_external.py`): fetches keyless `football-data.co.uk/fixtures.csv` (cached 6h in `data/cache/`, hard-blocked when older than `external_max_odds_age_hours` = 24h), de-vigs each 1X2 leg to the more conservative (lower) of bookmaker-average and Bet365 no-vig fair, and maps `external_series_div` (e.g. `{"epl": "E0", "championship": "E1"}`) via `soccer_series`. Enters post-only bids only when `sharp_fair - limit_price >= external_min_edge` (0.02) inside `[external_price_band_min, external_price_band_max]` (`[0.08, 0.80]`) at ~`external_stake_usd` ($1 target, bounded by Polymarket's 5-share minimum so actual tickets are ~$1.05–$1.45) target stake; unfilled bids are only pulled once edge drops below `external_cancel_min_edge` (0.01, hysteresis against churn) or the signal is blocked. For positions opened under this strategy, maker take-profit SELLs fire on scalp convergence once `sell_price >= max(entry + external_tp_min_profit_per_share (0.03), min(model_prob, entry * (1 + external_tp_pct (0.30))))` OR on overpricing (`sell_price - model_prob >= min_exit_edge`), pre-kickoff only. Live scans enforce one leg per match across open/filled positions. Entry GTD bids use `live_order_ttl_minutes` (720, capped at the pre-kickoff cutoff) so good bids retain FIFO queue priority instead of expiring every 2h; loop ticks have a hard wall-clock budget (`live_tick_timeout_sec`, default 180s), run `maintain_live` exclusively in the loop process (cross-process locked, never from widget status refreshes), and report fail-closed error ticks explicitly without overwriting cached equity. |
| `hyperliquid` | Paper HL perp config and public API URL (`https://api.hyperliquid.xyz` — read-only market data in paper mode). |
| `hyperliquid_testnet` | Testnet loop risk envelope (`isolated` margin, leverage caps, min stop bps, maker TP flag, poll interval) plus `mandates` per coin and `shadow_sleeves` list. |
| `mandates.<COIN>.pyramid` | Optional Taste & Scale block: `starter_frac` (e.g. `0.5`), `add_r` (e.g. `[0.6, 1.4]`), `add_mult` (tranche sizes relative to starter, e.g. `[1.0, 0.7]`), `max_adds`. |
| `perp_venues.<venue>` | Paper DEX sleeves (`dydx`, `aster`, `lighter`): `enabled`, `execution_mode` (must be `"paper"`), `virtual_capital_usd`, `leverage`, `risk_usd`, `max_margin_per_position_usd`, `max_positions`, `stop`, `tp_rr`, `exit_flip`, `taker_fee_bps` / `maker_fee_bps` / `slip_bps`, `cooldown_min`, `coins`, and `signal` (default `ema_state` 15m 9/21 ADX≥20). |

Useful environment variables: `AUTOTRADER_HOME` (project root for the widget), `AUTOTRADER_CONFIG`, `AUTOTRADER_DATA_DIR`, `HL_MASTER_ADDRESS` (default public address for `wallet-balance` and testnet agent check), `PM_SAFE_WALLET` / `PM_OWNER_ADDRESS` (optional owner-admin defaults).

## Project layout

```
src/autotrader/            Core engine: live_pm, live_hl_testnet, hl_portfolio, risk, polymarket client,
                           backtest_hl, hl_shadow_lab, hl_status (widget snapshot builder), storage (SQLite),
                           keychain (macOS security CLI wrapper), venue_paper (multi-DEX paper engine)
src/autotrader/venues/     Read-only VenueAdapter SDK + dYdX v4, Aster (fapi v3), Lighter, Hyperliquid adapters
native-widget/             SwiftUI widget source (AutoTraderWidget.swift)
scripts/                   build_widget.sh and quant/backtest research scripts
tests/                     Offline unit tests (103 tests: signals, external sharp-fair odds, brackets, risk guards, Keychain, adapters, paper engine)
docs/                      Adapter SDK guide (ADDING_A_DEX.md) and widget screenshots
Setup.command              Double-clickable macOS installer + widget builder
config.example.json        Sanitized default configuration
```

## Honest limitations & risk disclaimer

- **This software can lose money.** Sports prediction markets and leveraged perpetuals are high-risk. There is no guarantee of edge, profit, or fill quality.
- Backtests, simulated paper fills, and testnet fills diverge from live mainnet execution (maker queue position, spread, slippage, latency, funding, liquidation cascades). Quant results reported during development have been sensitive to implementation bugs; treat all backtests and paper runs as hypotheses to falsify, not promises.
- Hyperliquid **mainnet** real-money trading is not enabled by default; HL real-order code in this repo targets testnet only. dYdX, Aster, and Lighter support in this release is **paper-only**.
- Polymarket availability depends on jurisdiction. You must comply with your local laws and Polymarket's terms of service and geographic eligibility rules (this tool does not include or endorse bypassing geo-restrictions).
- Not financial advice. Independent project, not affiliated with Polymarket, Hyperliquid, dYdX, Aster, Lighter, or any sports league.

## Roadmap (active development)

1. **Verified venue testnet execution adapters** — official testnet order placement for DEX adapters that support public testnets, still isolated from `venue_paper` and gated behind explicit config opt-in.
2. **More Adapter SDK venues** — GMX, Drift, Aevo and others following [`docs/ADDING_A_DEX.md`](docs/ADDING_A_DEX.md). Live real-money orders per venue remain disabled behind explicit opt-in and typed confirmation until verified.

## License

MIT — see [LICENSE](LICENSE).
