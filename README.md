# AutoTrader — Polymarket & Hyperliquid Trading Bot for macOS (SwiftUI Menu Bar App)

[![CI](https://github.com/eggy-e4e/auto-trader/actions/workflows/ci.yml/badge.svg)](https://github.com/eggy-e4e/auto-trader/actions/workflows/ci.yml)
[![Platform: macOS 14+](https://img.shields.io/badge/platform-macOS%2014%2B-blue.svg)](https://github.com/eggy-e4e/auto-trader)
[![SwiftUI](https://img.shields.io/badge/UI-SwiftUI%20%2B%20AppKit-orange.svg)](https://github.com/eggy-e4e/auto-trader)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://github.com/eggy-e4e/auto-trader)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**AutoTrader** is an open-source trading bot and native macOS menu bar widget for **Polymarket** (prediction markets / CLOB) and **Hyperliquid** (perpetual futures), plus read-only **dYdX Chain**, **Aster**, and **Lighter** adapters and widget themes included as **paper-only demo adapters, not actively traded**. A Python risk, execution, and quant engine runs underneath a glassmorphic **SwiftUI + AppKit** menu bar popover (with a toggleable floating desktop window mode).

It is built for traders and developers who want a small, inspectable **Polymarket trading bot** (post-only maker bids, external bookmaker sharp-fair odds, maker take-profit exits) and a **Hyperliquid testnet perpetuals bot** (per-pair strategy mandates, exchange-native stop-loss and locked maker take-profit, Taste & Scale pyramiding, multi-sleeve shadow research) that live in the macOS menu bar — not a browser tab.

> **macOS only · Paper/mock by default · MIT licensed.**
> Multi-DEX adapters (`dYdX`, `Aster`, `Lighter`) are strictly **paper-only** — **paper-only demo adapters, not actively traded**. They ship with `"enabled": false`, flat positions, no background price/funding polling, and adapter code + widget themes retained to demonstrate multi-DEX support. Historical paper P&L shown on their screens comes from earlier demo runs and is **not** a strategy this project relies on. Polymarket defaults to `paper` and Hyperliquid order routing is hard-guarded to **testnet** (`assert_testnet_url`).

## What it trades — at a glance

| Venue | Default mode | Real-money orders | Execution & custody | UI theme |
| --- | --- | --- | --- | --- |
| **Polymarket** (sports & prediction markets) | Paper | **Yes — opt-in live CLOB** with `--confirm LIVE` and a revocable CLOB-scoped session key (Deposit Wallet Option A custody) | Python CLOB client; post-only GTD maker bids, maker exit sells, post-timeout open-order reconciliation | Coral red |
| **Hyperliquid Testnet** (perpetuals) | Testnet mock orders | **$0 real money** — mock USDC orders on Hyperliquid's testnet exchange; mainnet API used read-only for public market data | Python `hyperliquid-python-sdk` client with hard testnet URL guard; isolated margin, SL/TP, maker TP | Mint green |
| **dYdX Chain** (v4) | Paper demo (disabled by default, `enabled: false`) | **No** — `assert_paper_only` raises `PermissionError` on any non-paper mode | Read-only `VenueAdapter` public mids/candles + local paper fills with explicit taker/maker fees & slippage; demo only, not actively traded | Indigo |
| **Aster** | Paper demo (disabled by default, `enabled: false`) | **No** — paper-only | Same shared paper perp engine (`venue_paper.py`); demo only, not actively traded | Champagne on espresso |
| **Lighter** | Paper demo (disabled by default, `enabled: false`) | **No** — paper-only | Same shared paper perp engine (`venue_paper.py`); demo only, not actively traded | Ice silver on slate |

## Screenshots

Captured directly from the live macOS menu bar popover (`406×476` compact, `406×746` full outer popover bounds).

| Prediction (Polymarket) · Compact | Prediction (Polymarket) · Full |
| --- | --- |
| ![Polymarket Prediction trading bot macOS menu bar widget in Compact mode](docs/screenshots/pm-compact.jpg) | ![Polymarket live equity, budgets and open bids in Full mode](docs/screenshots/pm-full.jpg) |

| Hyperliquid Testnet · Compact position rows | Hyperliquid Testnet · Full dashboard |
| --- | --- |
| ![Hyperliquid testnet perpetuals compact position rows with direction, leverage and SL TP](docs/screenshots/hl-compact.jpg) | ![Hyperliquid testnet mandates, exposure mode and locked TP perp cards](docs/screenshots/hl-full.jpg) |

| Per-platform PerpDEX themes | Per-platform PerpDEX themes |
| --- | --- |
| ![dYdX paper perpetuals full view with indigo platform theme](docs/screenshots/dydx-paper-full.jpg) | ![Aster paper perpetuals compact view with champagne brand theme](docs/screenshots/aster-paper-compact.jpg) |
| ![Lighter paper perpetuals compact view with ice-silver brand theme](docs/screenshots/lighter-paper-compact.jpg) | ![Compact in-app Perp venue dropdown with hover highlight](docs/screenshots/venue-menu.jpg) |

## Features

- **Native macOS menu bar app (default) or floating desktop window** — lives as a menu bar status item (`NSStatusItem` + `NSPopover`, `LSUIElement` agent app with no Dock icon clutter). Click to open the themed popover; right-click for *Open Polymarket*, *Open Hyperliquid*, *Settings…*, and *Quit Widget (bots keep running)*. One header click (`macwindow` icon) toggles to a borderless, pinnable floating desktop window and back. Closing the popover never stops running trading loops.
- **Prediction / PerpDEX switcher + custom in-app venue menu** — compact text mode switcher with status dots, and a narrow custom SwiftUI in-app venue dropdown (not a native AppKit `NSMenu`) with logo icons, checkmark selection, and hover highlight/cursor feedback. Switching venue changes the **whole Perp view theme** to that platform's brand palette (gradients, glow, cards, pills, buttons) — HL mint, dYdX indigo, Aster champagne, Lighter ice-silver.
- **Two layout densities with icon toggle** — `list.bullet` **Compact** (`380×450` root content) for balance/free USDC/uPnL/open trades at a glance, and `square.grid.2x2` **Full** (`380×720` root content) for budgets, risk guards, tabs, and detail cards. Heights stay constant across tabs, venues, and position counts — toggling never makes the popover jump. Position rows separate order info, 2-line direction/leverage, SL/TP brackets, and uPnL/ROE.
- **Hover-stable kill switch on the LIVE / PAPER pill** — leading indicator slot is fixed-size so dot → power icon on hover never shifts layout. Click once to arm a red `STOP?` (auto-disarms after 4s); click again to confirm. Flattens only its own scope: HL testnet positions, Polymarket open bids, or just the active DEX's paper positions.
- **Polymarket `external_sharp_fair` strategy** — fades crowd/brand bias using external bookmaker 1X2 odds from keyless `football-data.co.uk` CSVs (cached 6h, hard-blocked if older than 24h). De-vigs each leg to the *more conservative* of bookmaker-average and Bet365 no-vig fair. Posts maker GTD bids only when `sharp_fair - limit_price >= external_min_edge` (2¢) inside a price band, pulls stale bids with hysteresis (`external_cancel_min_edge`, 1¢) to avoid churn, sizes ~$1 dog tickets within Polymarket minimum-share constraints, and exits via maker take-profit sells on convergence or overpricing before kickoff.
- **Polymarket Option A session-key custody** — CLOB-scoped **session key** for a Deposit Wallet (no withdrawal permissions, revocable on-chain anytime). Master EOA private keys are never stored in `.env`/config, never accepted by the widget, and only entered via hidden terminal `getpass` prompts for one-time owner actions.
- **macOS Keychain Settings (gear icon)** — grouped masked `SecureField` inputs store secrets in **macOS Keychain** (`com.autotrader.keys`) via native `Security.framework` (`SecItem*`) APIs, passing values to Python over stdin (never CLI arguments) and verifying after write. Items get macOS's **default creator-only ACL** (never `-T /usr/bin/security` or `-A`), `kSecAttrAccessibleWhenUnlockedThisDeviceOnly` (requires unlocked login session, never iCloud-synced), and non-interactive reads so background loops never block on modal prompts. Because `/usr/bin/security` is not trusted on the ACL, external processes running `security find-generic-password -w` trigger macOS confirmation instead of silently dumping keys; legacy items previously written with `-T /usr/bin/security` are replaced with a clean ACL on overwrite (`key-set`). Note the local boundary: the owning Python interpreter binary is the ACL's trusted app so unattended loops can read without prompts, meaning other scripts run by that same interpreter share that local trust. Precedence: process env → Keychain → `.env`. Master EOA keys are never accepted.
- **Post-timeout CLOB order reconciliation** — live loop ticks run under a wall-clock budget (`live_tick_timeout_sec`, default 180s). If a tick times out after an order may have been accepted by the exchange, the loop reconnects its HTTP client and fresh DB connection, fetches exchange open orders, and runs `reconcile_open_orders` so untracked buys/sells are re-adopted into maintenance/cancel logic and falsely marked `CANCELED` rows restored — fail-closed if reconnect/reconcile fails.
- **Per-pair Hyperliquid testnet mandates** — independent signal (`donchian`, `ema_cross`, `rsi_mr`, `bollinger_mr`, `macd_cross`, `vol_breakout`, `ema_state`), timeframe, leverage, isolated margin, and stop distance per coin.
- **Locked maker TP + exchange SL** — native reduce-only `Stop Market` SL and `Take Profit Limit` TP (`triggerPx == limitPx`) on Hyperliquid testnet, re-protected if a leg goes missing; bracket percentages measured from entry price, never mark.
- **Taste & Scale pyramiding** — fractional starter ("taste"), tranche adds at configured `+R` multiples, and stop ratcheting that never loosens (locks floor on original entry after add 1 and blended breakeven+ after add 2).
- **Multi-sleeve shadow lab** — mirrors live mandates and runs parallel strategy styles (trend, scalp, momentum, funding-carry) at zero order risk.
- **Multi-DEX paper engine + Adapter SDK** — independent mock $1,000 equity accounts per paper DEX with fee/slippage modeling, SL/TP and exit-flip logic, cooldowns, and margin caps. Clean `VenueAdapter` interface (`src/autotrader/venues/base.py`) and guide in [`docs/ADDING_A_DEX.md`](docs/ADDING_A_DEX.md) for adding GMX, Aevo, Drift, or any venue with public candles and mids.
- **One-step macOS setup** — double-click `Setup.command` to verify Xcode CLT and Python ≥3.11, create `.venv`, install dependencies, seed gitignored config/`data/` (`0700`), run offline tests, build the SwiftUI widget with `swiftc`, and launch it. 233 Hyperliquid coin logos are bundled under `assets/icons/coins/`, with automatic QuickLook conversion fallback for new listings.

## FAQ (common questions)

**Is this an open-source Polymarket trading bot that runs on a Mac?**
Yes. AutoTrader is MIT-licensed, written in Python (execution/risk engine) and SwiftUI (native macOS menu bar widget), and supports both paper trading and opt-in live Polymarket CLOB trading via `pm-live-loop --confirm LIVE`.

**Does it support real-money Hyperliquid mainnet trading?**
No. Real-order Hyperliquid code in this repository targets **testnet only** (mock USDC on Hyperliquid's test exchange). Mainnet endpoints are used read-only for public market data. The testnet client refuses mainnet URLs via `assert_testnet_url`.

**Can AutoTrader place real orders on dYdX, Aster, or Lighter?**
No. They are **paper-only demo adapters, not actively traded**: `perp_venues.<venue>.enabled` is `false` by default so the background loop does no price or funding fetches for them, and all demo positions have been flattened. Their adapter code and platform widget themes remain in the app so you can inspect multi-DEX UI and architecture. Any losses recorded in their closed paper history are from a paused demo run, not from a live strategy. The shared paper engine enforces `execution_mode == "paper"` via `assert_paper_only` on every tick, snapshot, and widget action. Adapters are read-only HTTPS clients with no signing keys; any keys saved in Settings for those venues are stored in Keychain and unused by the paper engine.

**Does the app store my master wallet private key?**
No. For Polymarket live trading it uses a CLOB-scoped session key (Deposit Wallet custody), which cannot withdraw funds and can be revoked. Master keys are only entered interactively via hidden terminal prompts for explicit owner actions (such as authorizing a session key), and API/agent secrets entered in the widget go directly into macOS Keychain.

**Can I use it as a floating desktop widget instead of a menu bar app?**
Yes. Menu bar is the default surface (`widget_surface_mode_v1 = "menubar"`). Click the window icon in the widget header to switch to an always-on-top capable, draggable borderless floating desktop window; click `menubar.rectangle` to switch back. Your choice persists across launches.

**How do I add support for another DEX or perp venue?**
Implement `VenueAdapter` (`src/autotrader/venues/base.py`) with public `mids()` and `candles()`, register it in `venues`, add a brand icon under `assets/brand/` and an entry to the widget venue list, and configure `perp_venues.<id>` with `"execution_mode": "paper"`. See [`docs/ADDING_A_DEX.md`](docs/ADDING_A_DEX.md).

## Safety & custody model

- Defaults are `paper` (Polymarket) and `testnet` (Hyperliquid). The Hyperliquid testnet client refuses mainnet URLs (`assert_testnet_url`), and its agent key is stored locally with `0600` permissions.
- **Multi-DEX paper engine enforces `execution_mode == "paper"`** via `assert_paper_only` — setting `"live"` or `"testnet-live"` raises `PermissionError`.
- Polymarket live loop requires explicit `--confirm LIVE` and a session key. Owner key transfers are restricted to owner-derived wallets (plus optional `PM_SAFE_WALLET`).
- Widget kill switch and `data/STOP` file let you halt real loops without killing unrelated processes; closing or quitting the widget leaves daemons running cleanly unless you explicitly stop them.
- `.env`, local `config.json`, and the entire `data/` directory (keys, databases, caches, logs, research reports) are excluded from git by `.gitignore`.

## Requirements

- macOS **14 (Sonoma)** or newer, with Xcode Command Line Tools (`xcode-select --install`).
- Python **3.11+** (developed and tested on Python 3.12 arm64).
- Internet access for public market data; free testnet USDC drip for Hyperliquid testnet orders.

## Quick start

### Option A — Double-click (`Setup.command`)

1. Clone or download this repository on a Mac.
2. In Finder, right-click `Setup.command` → **Open** (macOS Gatekeeper prompt for first run). If Terminal blocks it, run `chmod +x Setup.command` once in Terminal and open it again.
3. Look for the icon in the top-right macOS **menu bar** (right-click it if you want quick links or Settings), or click the header window icon to float it on your desktop. Use the gear icon to store session/agent keys in macOS Keychain.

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

# 3. Run unit tests (105 tests, offline)
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -q

# 4. Build and open the native widget
./scripts/build_widget.sh
open native-widget/AutoTraderWidget.app
```

If you move the `.app` outside the repo, set `AUTOTRADER_HOME=/path/to/auto-trader` in the environment (or `defaults write com.autotrader.widget autotrader_project_root -string /path/to/auto-trader`) so the widget can locate `.venv/bin/python` and `src/autotrader`. Brand PNGs load from `assets/brand/` relative to the project root.

### Running the loops

The widget is a control and status surface — it calls the Python CLI (`python -m autotrader ...`) for actions and snapshots, while trading loops run in their own processes (e.g. via launchd on macOS):

```bash
# Hyperliquid TESTNET loop (mock money; per-coin mandates + Taste & Scale + shadow sleeves)
PYTHONPATH=src .venv/bin/python -m autotrader.live_hl_testnet

# Multi-DEX PAPER demo loop (paper-only demo adapters, not actively traded — disabled by default via enabled:false; $0 real money)
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-loop
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-loop --once     # single tick, useful for testing
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-status          # JSON snapshot for all venues
PYTHONPATH=src .venv/bin/python -m autotrader venue-paper-action dydx toggle-off   # flatten & pause dYdX paper sleeve

# Keychain / Settings (never prints secrets; key-set reads the secret from stdin, never argv)
PYTHONPATH=src .venv/bin/python -m autotrader key-status
pbpaste | PYTHONPATH=src .venv/bin/python -m autotrader key-set ASTER_API_KEY
PYTHONPATH=src .venv/bin/python -m autotrader key-delete ASTER_API_KEY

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

Widget `UserDefaults` keys (domain `com.autotrader.widget`): `widget_mode_v1` (`polymarket` / `hyperliquid`), `widget_compact_v1` (`true` / `false`), `widget_surface_mode_v1` (`menubar` / `window`).

## Project layout

```
src/autotrader/            Core engine: live_pm, live_hl_testnet, hl_portfolio, risk, polymarket client,
                           pm_external (sharp-fair odds), backtest_hl, hl_shadow_lab, hl_status (snapshot builder),
                           storage (SQLite), keychain (native Security.framework Keychain storage), venue_paper (multi-DEX paper engine)
src/autotrader/venues/     Read-only VenueAdapter SDK + dYdX v4, Aster (fapi v3), Lighter, Hyperliquid adapters
native-widget/             SwiftUI widget source (AutoTraderWidget.swift)
assets/brand/              Brand logo PNGs used by the widget header, venue menu, and menu bar status icon
docs/                      Adapter SDK guide (ADDING_A_DEX.md) and widget screenshots
scripts/                   build_widget.sh and quant/backtest research scripts
tests/                     Offline unit tests (109 tests: signals, external sharp-fair odds, brackets, risk guards,
                           reconciliation, Keychain, adapters, paper engine)
Setup.command              Double-clickable macOS installer + widget builder
llms.txt                   Machine-readable project summary for LLM tools and AI crawlers
config.example.json        Sanitized default configuration
```

## Honest limitations & risk disclaimer

Full numbers — frozen out-of-sample perp tests (no broad cross-coin edge found), the paused multi-DEX paper demo losses (−$82.73 across 145 closed paper trades), and tiny-sample Polymarket CLV stats — are documented in **[`docs/RESULTS.md`](docs/RESULTS.md)**. Fee, slippage, funding sign, and mainnet-restatement math across sleeves is documented in **[`docs/COST_MODEL.md`](docs/COST_MODEL.md)**.

- **This software can lose money.** Sports prediction markets and leveraged perpetuals are high-risk. There is no guarantee of edge, profit, or fill quality.
- Backtests, simulated paper fills, and testnet fills diverge from live mainnet execution (maker queue position, spread, slippage, latency, funding, liquidation cascades). Quant research on this codebase found most 1m trend baselines had zero gross edge after walk-forward testing; treat all backtests and paper runs as hypotheses to falsify, not promises.
- Hyperliquid **mainnet** real-money trading is not enabled by default; HL real-order code in this repo targets testnet only. dYdX, Aster, and Lighter support in this release is **paper-only**.
- Polymarket availability depends on jurisdiction. You must comply with your local laws and Polymarket's terms of service and geographic eligibility rules (this tool does not include or endorse bypassing geo-restrictions).
- Not financial advice. Independent project, not affiliated with Polymarket, Hyperliquid, dYdX, Aster, Lighter, or any sports league.

## Roadmap (active development)

1. **Verified venue testnet execution adapters** — official testnet order placement for DEX adapters that support public testnets, still isolated from `venue_paper` and gated behind explicit config opt-in.
2. **More Adapter SDK venues** — GMX, Drift, Aevo and others following [`docs/ADDING_A_DEX.md`](docs/ADDING_A_DEX.md). Live real-money orders per venue remain disabled behind explicit opt-in and typed confirmation until verified.

## Contributing & contributors

Contributions are welcome — see **[`CONTRIBUTING.md`](CONTRIBUTING.md)** for setup, test commands, and hard safety rules (paper/testnet only, no mainnet order code, no `.env`/`data/`/keys in PRs, every venue via `VenueAdapter` + `assert_paper_only`). Good starter tasks are labelled [`good first issue`](https://github.com/eggy-e4e/auto-trader/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22).

- Every PR requires **human maintainer review**; **nothing is auto-merged**. PRs must pass unit tests, ruff lint, gitleaks secret scan, and the safety check.
- AI/bot-assisted PRs are welcome, but **the author is responsible** for the code — and PRs that don't change behaviour (pure formatting or trivial churn) are closed.

### Contributors

<!-- CONTRIBUTORS:START -->
<!-- All-contributors-style credit table. Auto-updated by scripts/update_contributors.py. -->
| Contributor | Rank | Points | Merged PRs | Contributions |
|---|---:|---:|---:|---|
| _Be the first contributor — see [`good first issue`](https://github.com/eggy-e4e/auto-trader/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)_ | — | — | — | Adapters, features, fixes, docs |
<!-- CONTRIBUTORS:END -->

Full ranking and scoring rules are in [`CONTRIBUTORS.md`](CONTRIBUTORS.md), generated by `scripts/update_contributors.py` and refreshed daily by a scheduled workflow. Points weight merged PRs as **adapter (5) > feature (3) > fix (2) > docs (1)** and skip bot authors and trivial diffs (fewer than 10 changed lines).

### Contributor recognition — no money on offer

There is **no money on offer** for contributing to AutoTrader: no paid bounties, no cash rewards, no token allocations. What contributors receive is:

1. **Credit** — your GitHub handle in the contributor table above and in commit history.
2. **A ranking** — a place on the weighted leaderboard in [`CONTRIBUTORS.md`](CONTRIBUTORS.md).
3. **Review from maintainers** — substantive code review and feedback on your pull requests.

## License

MIT — see [LICENSE](LICENSE).
