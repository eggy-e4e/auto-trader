import json
import math
import signal
import time
from datetime import datetime, timezone

from eth_account import Account
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
import hyperliquid.utils.constants as C

from . import storage
from .config import DATA_DIR, load_config
from .risk.hyperliquid import evaluate_perp_order
from .util import utc_iso

TESTNET_URL = "https://api.hyperliquid-testnet.xyz"
STOP_FILE = DATA_DIR / "HL_TESTNET_STOP"
AGENT_KEY_PATH = DATA_DIR / "hl_testnet_agent.json"
HALT_MODULE = "hl_testnet"

SCHEMA_TN = """
CREATE TABLE IF NOT EXISTS hl_testnet_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    size REAL NOT NULL,
    entry_price REAL NOT NULL,
    sl_price REAL NOT NULL,
    tp_price REAL NOT NULL,
    leverage REAL NOT NULL,
    margin REAL NOT NULL,
    entry_oid TEXT,
    opened_at TEXT NOT NULL,
    open_ts_ms INTEGER NOT NULL,
    status TEXT NOT NULL,
    closed_at TEXT,
    exit_price REAL,
    pnl REAL,
    close_reason TEXT,
    strategy TEXT DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_hl_tn_open_coin ON hl_testnet_trades(coin) WHERE status='OPEN';
CREATE TABLE IF NOT EXISTS hl_testnet_pending (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    size REAL NOT NULL,
    limit_px REAL NOT NULL,
    stop_frac REAL NOT NULL,
    tp_rr REAL NOT NULL,
    leverage REAL NOT NULL,
    oid TEXT,
    strategy TEXT,
    placed_ts_ms INTEGER NOT NULL,
    ttl_ms INTEGER NOT NULL,
    signal_t INTEGER,
    status TEXT NOT NULL DEFAULT 'PENDING',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hl_tn_pending_coin ON hl_testnet_pending(coin, status);
"""


def ensure_tables(conn):
    conn.executescript(SCHEMA_TN)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(hl_testnet_trades)").fetchall()}
    if "strategy" not in cols:
        conn.execute("ALTER TABLE hl_testnet_trades ADD COLUMN strategy TEXT DEFAULT ''")
    conn.commit()


def assert_testnet_url(base_url):
    if base_url != C.TESTNET_API_URL or base_url == C.MAINNET_API_URL:
        raise ValueError(f"Refusing non-testnet Hyperliquid URL: {base_url}")
    return base_url


def get_testnet_clients():
    base_url = assert_testnet_url(C.TESTNET_API_URL)
    if AGENT_KEY_PATH.exists():
        data = json.loads(AGENT_KEY_PATH.read_text(encoding="utf-8"))
        master = data["master"]
        agent = Account.from_key(data["private_key"])
        if agent.address.lower() != data["agent_address"].lower():
            raise RuntimeError("Stored agent key does not match recorded agent address")
    else:
        from .envfile import load_env
        from .keychain import get_secret

        load_env()
        pk = (get_secret("HL_AGENT_PRIVATE_KEY") or os.environ.get("HL_AGENT_PRIVATE_KEY") or "").strip()
        master = (get_secret("HL_MASTER_ADDRESS") or os.environ.get("HL_MASTER_ADDRESS") or "").strip()
        if not pk or not master:
            raise RuntimeError("Missing HL testnet agent: run hl_testnet_authorize, or save HL_AGENT_PRIVATE_KEY and HL_MASTER_ADDRESS in Keychain/.env")
        agent = Account.from_key(pk)
    aex = Exchange(agent, base_url=base_url, account_address=master)
    info = Info(base_url, skip_ws=True)
    return aex, info, master


def format_price(p, sz_dec):
    if p <= 0:
        return 0.0
    sig_dec = max(0, 5 - (math.floor(math.log10(p)) + 1)) if p >= 1 else 6
    dec = min(6 - sz_dec, sig_dec)
    return float(f"{p:.{dec}f}")


def format_size(sz, sz_dec):
    units = math.floor(sz * (10 ** sz_dec) + 1e-9)
    if units <= 0:
        return 0.0
    return float(f"{units / (10 ** sz_dec):.{sz_dec}f}")


def effective_leverage(requested_lev, max_lev_cap, coin_max_lev):
    lev = min(float(requested_lev), float(max_lev_cap), float(coin_max_lev))
    return max(1, int(math.floor(lev + 1e-9)))


def cluster_allows_new_position(coin, open_coins, cfg):
    max_open = int(cfg.get("max_open_positions", 1))
    if max_open > 0 and len(open_coins) >= max_open:
        return False
    clusters = cfg.get("correlation_clusters") or {}
    for members in clusters.values():
        group = list(members)
        if coin in group:
            held_in_group = sum(1 for c in open_coins if c in group)
            if held_in_group >= int(cfg.get("cluster_max_positions", 1)):
                return False
    return True


def ema_series(vals, span):
    alpha = 2.0 / (span + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(alpha * v + (1 - alpha) * out[-1])
    return out


def ema_cross(closes, fast, slow):
    if len(closes) < slow + 3:
        return None
    ef = ema_series(closes, fast)
    es = ema_series(closes, slow)
    if ef[-1] > es[-1] and ef[-2] <= es[-2]:
        return "BUY"
    if ef[-1] < es[-1] and ef[-2] >= es[-2]:
        return "SELL"
    return None


def size_position(entry_px, stop_frac, leverage, cfg, sz_dec, equity):
    risk_eq_frac = float(cfg.get("risk_equity_frac", 0.02))
    risk_budget = min(cfg["risk_per_trade_usd"], cfg["max_risk_per_trade_usd"], equity * risk_eq_frac)
    margin_cap_notional = cfg["max_margin_per_position_usd"] * leverage
    notional_target = min(margin_cap_notional, risk_budget / stop_frac)
    size = format_size(notional_target / entry_px, sz_dec)
    notional = size * entry_px
    risk_usd = notional * stop_frac
    margin = notional / leverage
    if notional < cfg["min_order_notional_usd"]:
        return 0.0, 0.0, 0.0, 0.0
    return size, round(notional, 6), round(margin, 6), round(risk_usd, 6)


def build_brackets(entry_px, side, stop_frac, rr_mult, sz_dec):
    if side == "BUY":
        sl = format_price(entry_px * (1 - stop_frac), sz_dec)
        tp = format_price(entry_px * (1 + stop_frac * rr_mult), sz_dec)
        tick = 10 ** (-min(6 - sz_dec, max(0, 5 - (math.floor(math.log10(entry_px)) + 1))))
        while sl >= entry_px:
            sl = format_price(sl - tick, sz_dec)
        while tp <= entry_px:
            tp = format_price(tp + tick, sz_dec)
    else:
        sl = format_price(entry_px * (1 + stop_frac), sz_dec)
        tp = format_price(entry_px * (1 - stop_frac * rr_mult), sz_dec)
        tick = 10 ** (-min(6 - sz_dec, max(0, 5 - (math.floor(math.log10(entry_px)) + 1))))
        while sl <= entry_px:
            sl = format_price(sl + tick, sz_dec)
        while tp >= entry_px:
            tp = format_price(tp - tick, sz_dec)
    return sl, tp


def _sz_decimals(info):
    meta = info.meta()
    return {u["name"]: int(u["szDecimals"]) for u in meta["universe"]}


_META_CACHE = {"ts": 0.0, "max_lev": None}


def _max_leverages(info):
    if _META_CACHE["max_lev"] is not None and time.time() - _META_CACHE["ts"] < 3600.0:
        return _META_CACHE["max_lev"]
    meta = info.meta()
    out = {u["name"]: int(u["maxLeverage"]) for u in meta["universe"]}
    _META_CACHE["ts"] = time.time()
    _META_CACHE["max_lev"] = out
    return out


def _exchange_positions(info, master):
    st = info.user_state(master)
    return {p["position"]["coin"]: p["position"] for p in st.get("assetPositions", []) if abs(float(p["position"]["szi"])) > 0}


def _open_orders_for(info, master, coin):
    return [o for o in info.open_orders(master) if o.get("coin") == coin]


def _cancel_all_orders(aex, info, master):
    oo = info.open_orders(master)
    if oo:
        aex.bulk_cancel([{"coin": o["coin"], "oid": o["oid"]} for o in oo])
        time.sleep(0.4)


def _panic_flatten(conn, aex, info, master, reason, sz_map):
    _cancel_all_orders(aex, info, master)
    mids = {k: float(v) for k, v in info.all_mids().items()}
    positions = _exchange_positions(info, master)
    for coin, pos in positions.items():
        szi = float(pos["szi"])
        sdec = sz_map.get(coin, 4)
        is_buy_close = szi < 0
        px = format_price(mids.get(coin, float(pos["entryPx"])) * (1.03 if is_buy_close else 0.97), sdec)
        res = aex.order(coin, is_buy_close, format_size(abs(szi), sdec), px, {"limit": {"tif": "Ioc"}}, reduce_only=True)
        storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_EMERGENCY_CLOSE", reason, str(res)[:200])
    time.sleep(0.5)
    _cancel_all_orders(aex, info, master)
    storage.log_signal(conn, HALT_MODULE, None, "HL_TN_PANIC", reason, f"flattened {len(positions)} positions")


def position_open_ts_ms(coin_fills, szi):
    target_side = 1 if float(szi) > 0 else -1
    q = 0.0
    open_t = None
    for f in sorted(coin_fills, key=lambda x: (int(x.get("time", 0)), int(x.get("tid", 0) or 0))):
        sz = abs(float(f.get("sz") or 0))
        if sz <= 0:
            continue
        delta = sz if f.get("side") == "B" else -sz
        new_q = q + delta
        opened_new = abs(q) < 1e-9 or (q * new_q < 0)
        q = new_q
        if abs(q) < max(sz * 1e-4, 1e-9):
            q = 0.0
            open_t = None
        elif opened_new or open_t is None:
            open_t = int(f.get("time", 0))
    if open_t is not None and (q > 0) == (target_side > 0):
        return open_t
    return int(time.time() * 1000)


def orphan_adoption_values(coin, pos, frontend_orders, open_ts_ms, cfg, sz_dec):
    szi = float(pos["szi"])
    side = "BUY" if szi > 0 else "SELL"
    ep = float(pos["entryPx"])
    lev = float((pos.get("leverage") or {}).get("value") or cfg.get("leverage", 5))
    sz = abs(szi)
    sl_px = tp_px = None
    for o in frontend_orders or []:
        if o.get("coin") != coin or not o.get("triggerPx"):
            continue
        ot = str(o.get("orderType", ""))
        if "Stop" in ot:
            sl_px = float(o["triggerPx"])
        elif "Take Profit" in ot:
            tp_px = float(o["triggerPx"])
    if sl_px is None or tp_px is None:
        f_sl, f_tp = build_brackets(ep, side, max(float(cfg.get("min_stop_bps", 30)) / 10000.0, 0.005), float(cfg.get("tp_rr_multiple", 2.0)), sz_dec)
        sl_px = sl_px if sl_px is not None else f_sl
        tp_px = tp_px if tp_px is not None else f_tp
    margin = float(pos.get("marginUsed") or (sz * ep / max(lev, 1e-9)))
    return (coin, side, sz, ep, sl_px, tp_px, lev, round(margin, 6), "adopted", utc_iso(), int(open_ts_ms))


def _mandate_cooldown_sec(cfg, coin, default_min=None):
    m = (cfg.get("mandates") or {}).get(coin) or {}
    mins = m.get("cooldown_min", default_min)
    if mins is None:
        mins = cfg.get("post_close_cooldown_minutes", 10)
    return max(0.0, float(mins) * 60.0)


def _reconcile(conn, info, master, coins, cfg=None):
    cfg = cfg or {}
    rows = conn.execute("SELECT * FROM hl_testnet_trades WHERE status='OPEN'").fetchall()
    pos_map = _exchange_positions(info, master)
    for r in rows:
        pos = pos_map.get(r["coin"])
        if pos is None:
            cooldown_sec = _mandate_cooldown_sec(cfg, r["coin"])
            fills = info.user_fills_by_time(master, int(r["open_ts_ms"]) - 2000)
            coin_fills = [f for f in fills if f.get("coin") == r["coin"] and int(f.get("time", 0)) >= int(r["open_ts_ms"]) - 2000]
            coin_fills.sort(key=lambda f: (int(f.get("time", 0)), int(f.get("tid", 0) or 0)))
            closed_pnl = sum(float(f.get("closedPnl") or 0) for f in coin_fills)
            fees = sum(float(f.get("fee") or 0) for f in coin_fills)
            pnl = round(closed_pnl - fees, 6)
            exit_fills = [f for f in coin_fills if float(f.get("closedPnl") or 0) != 0 or int(f.get("time", 0)) > int(r["open_ts_ms"]) + 5000]
            exit_px = float((exit_fills or coin_fills)[-1]["px"]) if (exit_fills or coin_fills) else r["entry_price"]
            override_reason = storage.kv_get(conn, f"hl_tn_close_reason_{r['coin']}", "") or ""
            storage.kv_set(conn, f"hl_tn_close_reason_{r['coin']}", "")
            reason = override_reason or "exchange_close"
            if not override_reason:
                if r["sl_price"] and abs(exit_px - r["sl_price"]) / r["entry_price"] < 0.003:
                    reason = "stop_loss"
                elif r["tp_price"] and abs(exit_px - r["tp_price"]) / r["entry_price"] < 0.003:
                    reason = "take_profit"
            closed_ms = int((exit_fills or coin_fills)[-1].get("time", 0)) if (exit_fills or coin_fills) else 0
            closed_at = datetime.fromtimestamp(closed_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" if closed_ms else utc_iso()
            conn.execute(
                "UPDATE hl_testnet_trades SET status='CLOSED', closed_at=?, exit_price=?, pnl=?, close_reason=? WHERE id=?",
                (closed_at, exit_px, pnl, reason, r["id"]),
            )
            storage.kv_set(conn, f"hl_tn_cd_{r['coin']}", str(time.time() + cooldown_sec))
            storage.log_signal(conn, HALT_MODULE, r["coin"], "HL_TN_CLOSE", reason, f"pnl=${pnl:+.4f} exit={exit_px} ({(r['strategy'] or 'legacy')[:40]})")
    open_db_coins = {r["coin"] for r in conn.execute("SELECT coin FROM hl_testnet_trades WHERE status='OPEN'").fetchall()}
    orphans = {c: p for c, p in pos_map.items() if c not in open_db_coins}
    if orphans:
        try:
            frontend_orders = info.frontend_open_orders(master)
        except Exception:
            frontend_orders = []
        all_fills = info.user_fills_by_time(master, int(time.time() * 1000) - 7 * 86400 * 1000)
        for coin, pos in orphans.items():
            coin_fills = [f for f in all_fills if f.get("coin") == coin]
            ots = position_open_ts_ms(coin_fills, pos["szi"])
            sdec = sz_dec_hint(coin, pos)
            vals = orphan_adoption_values(coin, pos, frontend_orders, ots, cfg, sdec)
            m_label = ((cfg.get("mandates") or {}).get(coin) or {}).get("label", "adopted")
            try:
                conn.execute(
                    """INSERT INTO hl_testnet_trades
                       (coin, side, size, entry_price, sl_price, tp_price, leverage, margin, entry_oid, opened_at, open_ts_ms, status, strategy)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?, 'OPEN', ?)""",
                    (*vals, m_label),
                )
                storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_ADOPT", f"{vals[1]} {vals[2]} @ {vals[3]}", f"adopted exchange position sl={vals[4]} tp={vals[5]}")
            except Exception as e:
                storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_ADOPT_ERR", str(e)[:120], "")
    conn.commit()


def sz_dec_hint(coin, pos):
    # Adoption only uses sz_dec for fallback brackets, never for sizing existing positions.
    hints = {"BTC": 5, "ETH": 4, "SOL": 2, "NEAR": 1, "HYPE": 2, "XMR": 2}
    return hints.get(coin, 2)


def _place_brackets(conn, aex, coin, side, size, sl_px, tp_px, sz_dec, maker_tp=True, grouping=True, only=None):
    from .hl_portfolio import make_bracket_orders
    real_sz = format_size(size, sz_dec)
    orders, grp = make_bracket_orders(coin, side, real_sz, sl_px, tp_px, sz_dec, maker_tp=maker_tp)
    if only == "sl":
        orders = [o for o in orders if o["order_type"]["trigger"]["tpsl"] == "sl"]
    elif only == "tp":
        orders = [o for o in orders if o["order_type"]["trigger"]["tpsl"] == "tp"]
    if not orders:
        return False
    t = aex.bulk_orders(orders, grouping=(grp if (grouping and only is None) else "na"))
    statuses = (t.get("response", {}).get("data", {}) or {}).get("statuses", []) if isinstance(t, dict) and t.get("status") == "ok" else []
    ok = len(statuses) == len(orders) and all(
        s == "waitingForTrigger" or (isinstance(s, dict) and ("resting" in s or "filled" in s))
        for s in statuses
    )
    storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_BRACKET", "ok" if ok else "failed", f"{side} sz={real_sz} sl={sl_px} tp={tp_px} maker_tp={maker_tp} -> {str(t)[:160]}")
    return ok


def _cancel_coin_orders(aex, info, master, coin):
    oo = info.open_orders(master)
    mine = [{"coin": o["coin"], "oid": o["oid"]} for o in oo if o.get("coin") == coin]
    if mine:
        try:
            aex.bulk_cancel(mine)
        except Exception:
            pass


def _flatten_coin(conn, aex, info, master, coin, sz_dec, reason, pos=None):
    pos = pos or _exchange_positions(info, master).get(coin)
    _cancel_coin_orders(aex, info, master, coin)
    if pos and abs(float(pos.get("szi") or 0)) > 0:
        szi = float(pos["szi"])
        is_buy_close = szi < 0
        mids = {k: float(v) for k, v in info.all_mids().items()}
        ref = mids.get(coin, float(pos["entryPx"]))
        px = format_price(ref * (1.02 if is_buy_close else 0.98), sz_dec)
        try:
            aex.order(coin, is_buy_close, format_size(abs(szi), sz_dec), px, {"limit": {"tif": "Ioc"}}, reduce_only=True)
            storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_COIN_CLOSE", reason, f"flattened single coin sz={szi} ref={ref}")
        except Exception as e:
            storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_BRACKET_FAIL", reason, f"flatten err {str(e)[:120]}")
    storage.kv_set(conn, f"hl_tn_cd_{coin}", str(time.time() + 120.0))


def _ensure_protective(conn, aex, info, master, pos, sz_dec, cfg, db_row=None, frontend_orders=None):
    from .hl_portfolio import classify_coin_orders
    coin = pos["coin"]
    if frontend_orders is None:
        try:
            frontend_orders = info.frontend_open_orders(master)
        except Exception:
            return True
    sls, tps, _ = classify_coin_orders(frontend_orders, coin)
    if sls and tps:
        return True
    side_szi = float(pos["szi"])
    real_sz = format_size(abs(side_szi), sz_dec)
    ep = float(pos["entryPx"])
    side = "BUY" if side_szi > 0 else "SELL"
    m = (cfg.get("mandates") or {}).get(coin) or {}
    stop_spec = m.get("stop") or {"mode": "fixed", "bps": max(float(cfg.get("min_stop_bps", 30)) * 4, 120)}
    frac = float(stop_spec["bps"]) / 10000.0 if stop_spec.get("mode") == "fixed" else max(float(stop_spec.get("min_bps", 60)), 100.0) / 10000.0
    tp_rr = float(m.get("tp_rr", cfg.get("tp_rr_multiple", 2.0)))
    maker_tp = bool(m.get("maker_tp", cfg.get("maker_tp", True)))
    fb_sl, fb_tp = build_brackets(ep, side, frac, tp_rr, sz_dec)
    sl_px = float(db_row["sl_price"]) if db_row is not None and db_row["sl_price"] else fb_sl
    tp_px = float(db_row["tp_price"]) if db_row is not None and db_row["tp_price"] else fb_tp
    if (side == "BUY" and sl_px >= ep) or (side == "SELL" and sl_px <= ep):
        sl_px = fb_sl
    if (side == "BUY" and tp_px <= ep) or (side == "SELL" and tp_px >= ep):
        tp_px = fb_tp
    ok_sl = bool(sls)
    ok_tp = bool(tps)
    if not ok_sl:
        ok_sl = _place_brackets(conn, aex, coin, side, real_sz, sl_px, tp_px, sz_dec, maker_tp, only="sl")
    if not ok_tp:
        ok_tp = _place_brackets(conn, aex, coin, side, real_sz, sl_px, tp_px, sz_dec, maker_tp, only="tp")
    storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_REPROTECT", "ok" if (ok_sl and ok_tp) else "failed", f"missing sl={not sls} tp={not tps}")
    return ok_sl and ok_tp


def _state_for_risk(conn, cfg, pos_map):
    cap = cfg["virtual_capital_usd"]
    realized_all = conn.execute("SELECT COALESCE(SUM(pnl),0) FROM hl_testnet_trades WHERE status='CLOSED'").fetchone()[0]
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    realized_day = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) FROM hl_testnet_trades WHERE status='CLOSED' AND closed_at LIKE ?",
        (day + "%",),
    ).fetchone()[0]
    upnl = sum(float(p.get("unrealizedPnl") or 0) for p in pos_map.values())
    eq = float(cap) + float(realized_all or 0) + upnl
    peak = max(float(storage.kv_get(conn, "hl_tn_peak_equity", cap)), eq)
    storage.kv_set(conn, "hl_tn_peak_equity", peak)
    return {
        "equity": eq,
        "peak_equity": peak,
        "open_positions": len(pos_map),
        "daily_realized_pnl": float(realized_day or 0),
    }


def _tf_bundle(info, coin, mandate, now_ms, cache):
    from .hl_portfolio import compute_signal_series, interval_for, candles_to_tf, tf_ms
    tf_min = int(mandate["tf_min"])
    key = (coin, tf_min, mandate["kind"], json.dumps(mandate["params"], sort_keys=True))
    ent = cache.get(key)
    if ent and now_ms - ent["ts"] < 15_000:
        return ent
    span_ms = tf_ms(tf_min)
    params = mandate["params"]
    need_bars = max(130, int(params.get("slow", 48)) * 4 + 40, int(params.get("lookback", 20)) * 3 + 40)
    start_ms = now_ms - (need_bars + 8) * span_ms
    raw = info.candles_snapshot(coin, interval_for(tf_min), start_ms, now_ms)
    tf = candles_to_tf(raw, tf_min, now_ms)
    min_need = max(60, int(params.get("slow", 48)) + 25)
    if len(tf["c"]) < min_need:
        return None
    dirs, atr_tf = compute_signal_series(tf, mandate["kind"], params)
    ent = {"ts": now_ms, "tf": tf, "dirs": dirs, "atr": atr_tf, "span_ms": span_ms}
    cache[key] = ent
    return ent


def _adopt_and_bracket(conn, aex, info, master, coin, pos, sdec, stop_frac, tp_rr, lev, maker_tp, label, entry_oid=None, open_ts_ms=None):
    szi = float(pos["szi"])
    side = "BUY" if szi > 0 else "SELL"
    real_sz = format_size(abs(szi), sdec)
    real_ep = float(pos["entryPx"])
    if real_sz <= 0:
        return False
    _cancel_coin_orders(aex, info, master, coin)
    sl_px, tp_px = build_brackets(real_ep, side, stop_frac, tp_rr, sdec)
    if not _place_brackets(conn, aex, coin, side, real_sz, sl_px, tp_px, sdec, maker_tp=maker_tp):
        storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_BRACKET_FAIL", "closing naked position immediately", "bracket placement failed after fill")
        _flatten_coin(conn, aex, info, master, coin, sdec, "bracket_fail_after_fill", pos=pos)
        return False
    margin = real_sz * real_ep / max(lev, 1.0)
    ots = int(open_ts_ms or (int(time.time() * 1000)))
    try:
        conn.execute(
            """INSERT INTO hl_testnet_trades
               (coin, side, size, entry_price, sl_price, tp_price, leverage, margin, entry_oid, opened_at, open_ts_ms, status, strategy)
               VALUES(?,?,?,?,?,?,?,?,?,?,?, 'OPEN', ?)""",
            (coin, side, real_sz, real_ep, sl_px, tp_px, lev, round(margin, 4), str(entry_oid) if entry_oid is not None else None, utc_iso(), ots, label),
        )
        conn.commit()
    except Exception as e:
        storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_ADOPT_ERR", str(e)[:120], "")
        return False
    storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_OPEN", f"{side} {real_sz} @ {real_ep} {lev:g}x iso [{label[:22]}]", f"SL {sl_px} / TP {tp_px} locked (maker_tp={maker_tp})")
    return True


def _process_pending_entries(conn, aex, info, master, hl, sz_map, pos_map):
    rows = conn.execute("SELECT * FROM hl_testnet_pending WHERE status='PENDING'").fetchall()
    if not rows:
        return pos_map
    open_oids = {str(o["oid"]) for o in info.open_orders(master)}
    now_ms = int(time.time() * 1000)
    open_db_coins = {r["coin"] for r in conn.execute("SELECT coin FROM hl_testnet_trades WHERE status='OPEN'").fetchall()}
    for p in rows:
        coin = p["coin"]
        m = (hl.get("mandates") or {}).get(coin) or {}
        pos = pos_map.get(coin)
        oid_str = str(p["oid"] or "")
        if pos:
            if coin not in open_db_coins:
                if _adopt_and_bracket(conn, aex, info, master, coin, pos, sz_map.get(coin, 2), float(p["stop_frac"]), float(p["tp_rr"]), float(p["leverage"]), bool(m.get("maker_tp", True)), p["strategy"] or m.get("label", "mandate"), entry_oid=p["oid"]):
                    conn.execute("UPDATE hl_testnet_pending SET status='FILLED' WHERE id=?", (p["id"],))
                    open_db_coins.add(coin)
                    conn.commit()
                    continue
            else:
                if oid_str and oid_str in open_oids:
                    try:
                        aex.cancel(coin, int(oid_str))
                    except Exception:
                        pass
                conn.execute("UPDATE hl_testnet_pending SET status='CANCELLED' WHERE id=?", (p["id"],))
                conn.commit()
            pos_map = _exchange_positions(info, master)
        else:
            if oid_str and oid_str not in open_oids:
                fills = info.user_fills_by_time(master, int(p["placed_ts_ms"]) - 5000)
                my_fills = [f for f in fills if f.get("coin") == coin and str(f.get("oid")) == oid_str]
                if my_fills:
                    closed_pnl = sum(float(f.get("closedPnl") or 0) for f in my_fills)
                    fees = sum(float(f.get("fee") or 0) for f in my_fills)
                    first = my_fills[0]
                    last = my_fills[-1]
                    side = "BUY" if first.get("side") == "B" else "SELL"
                    ep = float(first["px"])
                    qty = sum(float(f.get("sz") or 0) for f in my_fills if f.get("side") == ("B" if side == "BUY" else "A")) or float(p["size"])
                    xp = float(last["px"])
                    pnl = round(closed_pnl - fees, 6)
                    conn.execute(
                        """INSERT INTO hl_testnet_trades
                           (coin, side, size, entry_price, sl_price, tp_price, leverage, margin, entry_oid, opened_at, open_ts_ms, status, closed_at, exit_price, pnl, close_reason, strategy)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?, 'CLOSED', ?, ?, ?, 'exchange_close_fast', ?)""",
                        (coin, side, qty, ep, 0.0, 0.0, float(p["leverage"]), round(qty * ep / max(float(p["leverage"]), 1.0), 4), oid_str, utc_iso(), int(p["placed_ts_ms"]), utc_iso(), xp, pnl, p["strategy"] or ""),
                    )
                    storage.kv_set(conn, f"hl_tn_cd_{coin}", str(time.time() + _mandate_cooldown_sec(hl, coin)))
                    conn.execute("UPDATE hl_testnet_pending SET status='FILLED' WHERE id=?", (p["id"],))
                else:
                    conn.execute("UPDATE hl_testnet_pending SET status='CANCELLED' WHERE id=?", (p["id"],))
                conn.commit()
            elif now_ms - int(p["placed_ts_ms"]) >= int(p["ttl_ms"]):
                if oid_str:
                    try:
                        aex.cancel(coin, int(oid_str))
                    except Exception:
                        pass
                conn.execute("UPDATE hl_testnet_pending SET status='CANCELLED' WHERE id=?", (p["id"],))
                conn.commit()
    return _exchange_positions(info, master)


def _close_and_cancel_coin(conn, aex, info, master, coin, pos, sdec, reason, cooldown_sec):
    storage.kv_set(conn, f"hl_tn_close_reason_{coin}", reason)
    _cancel_coin_orders(aex, info, master, coin)
    szi = float(pos["szi"])
    is_buy_close = szi < 0
    mids = {k: float(v) for k, v in info.all_mids().items()}
    ref = mids.get(coin, float(pos["entryPx"]))
    px = format_price(ref * (1.015 if is_buy_close else 0.985), sdec)
    aex.order(coin, is_buy_close, format_size(abs(szi), sdec), px, {"limit": {"tif": "Ioc"}}, reduce_only=True)
    time.sleep(0.3)
    _cancel_coin_orders(aex, info, master, coin)
    storage.kv_set(conn, f"hl_tn_cd_{coin}", str(time.time() + max(0.0, cooldown_sec)))


def _pyramid_state_for_row(conn, coin, r):
    from .hl_portfolio import pyramid_spec
    key = f"hl_tn_pyr_{coin}"
    st = None
    raw = storage.kv_get(conn, key, "")
    if raw:
        try:
            st = json.loads(raw)
        except Exception:
            st = None
    ots = int(r["open_ts_ms"])
    if st and int(st.get("open_ts_ms", 0)) == ots and int(st.get("adds_done", 0)) < 99:
        return st
    st = {
        "open_ts_ms": ots,
        "adds_done": 0,
        "starter_size": float(r["size"]),
        "init_ep": float(r["entry_price"]),
        "init_r_unit": max(1e-12, abs(float(r["entry_price"]) - float(r["sl_price"]))),
        "cur_sl": float(r["sl_price"]),
        "tp_px": float(r["tp_price"]),
    }
    storage.kv_set(conn, key, json.dumps(st))
    return st


def _process_pyramid(conn, aex, info, master, hl, sz_map, pos_map, mandates, db_rows):
    from .hl_portfolio import best_book_prices, pyramid_sl_after_add, pyramid_spec
    added_any = False
    for coin, pos in list(pos_map.items()):
        m = mandates.get(coin) or {}
        pyr = pyramid_spec(m)
        r = db_rows.get(coin)
        if not pyr or not r:
            continue
        st = _pyramid_state_for_row(conn, coin, r)
        if st["adds_done"] >= pyr["max_adds"]:
            continue
        cur_sz = abs(float(pos["szi"]))
        side_pos = "BUY" if float(pos["szi"]) > 0 else "SELL"
        pval = abs(float(pos.get("positionValue") or 0))
        mark = (pval / cur_sz) if cur_sz > 0 and pval > 0 else 0.0
        if mark <= 0:
            continue
        sgn = 1.0 if side_pos == "BUY" else -1.0
        r_now = sgn * (mark - st["init_ep"]) / st["init_r_unit"]
        idx = st["adds_done"]
        if r_now < pyr["add_r"][idx]:
            continue
        try:
            bid, ask, spread_bps = best_book_prices(info, coin)
        except Exception:
            continue
        if spread_bps > float(m.get("max_spread_bps", hl.get("max_entry_spread_bps", 60.0))):
            continue
        sdec = sz_map.get(coin, 2)
        ref_px = ask if sgn > 0 else bid
        lev = float(pos.get("leverage", {}).get("value") or m.get("leverage", 5))
        max_margin = float(m.get("max_margin_usd", 24.0))
        add_sz = format_size(st["starter_size"] * pyr["add_mult"][idx], sdec)
        min_not = float(hl.get("min_order_notional_usd", 10.0))
        if add_sz * ref_px < min_not:
            add_sz = format_size((min_not + 0.6) / ref_px, sdec)
        # Keep blended position margin within per-position cap
        cur_not = cur_sz * mark
        room_not = max(0.0, max_margin * lev - cur_not)
        if add_sz * ref_px > room_not:
            add_sz = format_size(room_not / ref_px, sdec)
        if add_sz <= 0 or add_sz * ref_px < min_not * 0.95:
            continue
        lim_px = format_price(ref_px * (1.004 if sgn > 0 else 0.996), sdec)
        try:
            res = aex.order(coin, sgn > 0, add_sz, lim_px, {"limit": {"tif": "Ioc"}}, reduce_only=False)
        except Exception as e:
            storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_SCALE", "scale order error", str(e)[:140])
            continue
        statuses = (res.get("response", {}).get("data", {}) or {}).get("statuses", []) if isinstance(res, dict) and res.get("status") == "ok" else []
        st0 = statuses[0] if statuses and isinstance(statuses[0], dict) else {}
        if not (st0.get("filled") or st0.get("resting")):
            storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_SCALE", "scale order rejected", str(res)[:160])
            continue
        time.sleep(0.4)
        # If resting (shouldn't for Ioc, but guard) cancel immediately so entry-cleaner state stays consistent
        if st0.get("resting") and st0["resting"].get("oid") is not None:
            try:
                aex.cancel(coin, int(st0["resting"]["oid"]))
            except Exception:
                pass
        pos_new = _exchange_positions(info, master).get(coin)
        if not pos_new or (float(pos_new["szi"]) * sgn <= 0) or abs(float(pos_new["szi"])) <= cur_sz + 1e-9:
            storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_SCALE", "scale unconfirmed (no size increase)", f"wanted +{add_sz:g}")
            continue
        new_sz = format_size(abs(float(pos_new["szi"])), sdec)
        new_avg = float(pos_new["entryPx"])
        mark_new = abs(float(pos_new.get("positionValue") or 0)) / max(new_sz, 1e-12)
        new_sl = format_price(pyramid_sl_after_add(side_pos, st["init_ep"], st["init_r_unit"], new_avg, st["cur_sl"], st["adds_done"] + 1), sdec)
        if side_pos == "BUY" and new_sl >= mark_new * 0.998:
            new_sl = format_price(mark_new * 0.997, sdec)
        elif side_pos == "SELL" and new_sl <= mark_new * 1.002:
            new_sl = format_price(mark_new * 1.003, sdec)
        tp_px = float(st["tp_px"])
        maker_tp = bool(m.get("maker_tp", True))
        _cancel_coin_orders(aex, info, master, coin)
        ok = _place_brackets(conn, aex, coin, side_pos, new_sz, new_sl, tp_px, sdec, maker_tp=maker_tp)
        if not ok:
            time.sleep(0.3)
            fb_sl = format_price(mark_new * (0.992 if sgn > 0 else 1.008), sdec)
            ok = _place_brackets(conn, aex, coin, side_pos, new_sz, fb_sl, tp_px, sdec, maker_tp=maker_tp)
            if ok:
                new_sl = fb_sl
        if not ok:
            storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_BRACKET_FAIL", "pyramid bracket failed — flattening oversized position", f"sz={new_sz}")
            _flatten_coin(conn, aex, info, master, coin, sdec, "pyramid_bracket_fail", pos=pos_new)
            continue
        new_margin = round(new_sz * new_avg / max(lev, 1.0), 4)
        conn.execute(
            "UPDATE hl_testnet_trades SET size=?, entry_price=?, sl_price=?, tp_price=?, margin=? WHERE id=?",
            (new_sz, new_avg, new_sl, tp_px, new_margin, int(r["id"])),
        )
        st["adds_done"] = int(st["adds_done"]) + 1
        st["cur_sl"] = new_sl
        storage.kv_set(conn, f"hl_tn_pyr_{coin}", json.dumps(st))
        conn.commit()
        added_any = True
        storage.log_signal(
            conn, HALT_MODULE, coin, "HL_TN_SCALE",
            f"TASTE scale {st['adds_done'] + 1}/{1 + pyr['max_adds']} tranches",
            f"+{add_sz:g} → tot {new_sz:g} avg={new_avg} SL→{new_sl} ({r_now:.2f}R) TP {tp_px}",
        )
    return _exchange_positions(info, master) if added_any else pos_map


def tick_hl_testnet(conn):
    from .hl_portfolio import (
        best_book_prices, direction_allows, maker_touch_price, mandate_risk_cfg,
        pyramid_spec, size_for_mandate, stop_frac_at,
    )
    cfg_all = load_config()
    hl = cfg_all.get("hyperliquid_testnet")
    if not hl:
        raise RuntimeError("Missing hyperliquid_testnet in config.json")
    assert_testnet_url(hl.get("api_url", TESTNET_URL))
    ensure_tables(conn)
    aex, info, master = get_testnet_clients()
    sz_map = _sz_decimals(info)
    coins = hl.get("watch_coins") or list((hl.get("mandates") or {}).keys())

    _reconcile(conn, info, master, coins, hl)
    pos_map = _exchange_positions(info, master)
    state = _state_for_risk(conn, hl, pos_map)

    if STOP_FILE.exists() or storage.is_halted(conn, HALT_MODULE):
        if pos_map:
            _panic_flatten(conn, aex, info, master, "STOP file or halt active", sz_map)
        else:
            _cancel_all_orders(aex, info, master)
        conn.execute("UPDATE hl_testnet_pending SET status='CANCELLED' WHERE status='PENDING'")
        conn.commit()
        return "stopped_flat"

    max_dd = float(hl.get("max_drawdown_usd", 0) or 0)
    if max_dd > 0 and (state["peak_equity"] - state["equity"]) >= max_dd:
        _panic_flatten(conn, aex, info, master, "max drawdown breached", sz_map)
        conn.execute("UPDATE hl_testnet_pending SET status='CANCELLED' WHERE status='PENDING'")
        conn.commit()
        storage.set_halted(conn, HALT_MODULE, f"HL testnet max drawdown breached (eq {state['equity']:.2f})")
        return "halted_drawdown"

    daily_lim = float(hl.get("daily_loss_limit_usd", 0) or 0)
    entry_blocked = daily_lim > 0 and state["daily_realized_pnl"] <= -daily_lim

    db_rows = {r["coin"]: r for r in conn.execute("SELECT * FROM hl_testnet_trades WHERE status='OPEN'").fetchall()}
    frontend_orders = []
    try:
        frontend_orders = info.frontend_open_orders(master)
    except Exception:
        pass
    for coin, pos in list(pos_map.items()):
        if coin in coins and not _ensure_protective(conn, aex, info, master, pos, sz_map[coin], hl, db_row=db_rows.get(coin), frontend_orders=frontend_orders):
            _flatten_coin(conn, aex, info, master, coin, sz_map[coin], "protect_missing_after_retry", pos=pos)
        elif frontend_orders:
            from .hl_portfolio import classify_coin_orders
            _, _, entries = classify_coin_orders(frontend_orders, coin)
            for e in entries:
                try:
                    aex.cancel(coin, int(e["oid"]))
                except Exception:
                    pass

    now_ms = int(time.time() * 1000)
    mandates = hl.get("mandates") or {}
    tf_cache = {}

    # Bot-managed exits (exit_flip / time_stop) on exchange positions
    closed_something = False
    for coin, pos in list(pos_map.items()):
        m = mandates.get(coin) or {}
        r = db_rows.get(coin)
        if not r:
            continue
        exit_reason = None
        ts_min = m.get("time_stop_min")
        if ts_min and (now_ms - int(r["open_ts_ms"])) >= float(ts_min) * 60_000:
            exit_reason = "time_stop"
        if not exit_reason and m.get("exit_flip"):
            b = _tf_bundle(info, coin, m, now_ms, tf_cache)
            if b and b["dirs"]:
                i = len(b["dirs"]) - 1
                sct = int(b["tf"]["close_t"][i])
                d_now = int(b["dirs"][i])
                side_long = float(pos["szi"]) > 0
                opp = (side_long and d_now < 0) or ((not side_long) and d_now > 0)
                last_flip_sig = int(storage.kv_get(conn, f"hl_tn_flip_sig_{coin}", "0") or 0)
                if opp and sct > int(r["open_ts_ms"]) and sct > last_flip_sig:
                    storage.kv_set(conn, f"hl_tn_flip_sig_{coin}", str(sct))
                    exit_reason = "signal_flip"
        if exit_reason:
            cd_sec = _mandate_cooldown_sec(hl, coin)
            _close_and_cancel_coin(conn, aex, info, master, coin, pos, sz_map[coin], exit_reason, cd_sec)
            closed_something = True

    if closed_something:
        time.sleep(0.4)
        _reconcile(conn, info, master, coins, hl)
        pos_map = _exchange_positions(info, master)

    pos_map = _process_pending_entries(conn, aex, info, master, hl, sz_map, pos_map)
    db_rows = {r["coin"]: r for r in conn.execute("SELECT * FROM hl_testnet_trades WHERE status='OPEN'").fetchall()}
    pos_map = _process_pyramid(conn, aex, info, master, hl, sz_map, pos_map, mandates, db_rows)
    state = _state_for_risk(conn, hl, pos_map)

    if entry_blocked:
        return f"daily_lockout_idle_open={len(pos_map)}"
    if not mandates:
        return "protected_idle_no_mandates"

    max_lev_map = _max_leverages(info)
    pending_coins = {r["coin"] for r in conn.execute("SELECT coin FROM hl_testnet_pending WHERE status='PENDING'").fetchall()}
    open_db_coins = {r["coin"] for r in conn.execute("SELECT coin FROM hl_testnet_trades WHERE status='OPEN'").fetchall()}
    actions = []

    for coin in coins:
        m = mandates.get(coin)
        if not m or coin not in sz_map:
            continue
        if coin in pos_map or coin in open_db_coins or coin in pending_coins:
            continue
        if not cluster_allows_new_position(coin, list(pos_map.keys()), hl):
            continue
        if time.time() < float(storage.kv_get(conn, f"hl_tn_cd_{coin}", "0") or 0):
            continue

        b = _tf_bundle(info, coin, m, now_ms, tf_cache)
        if not b:
            continue
        tf, dirs, atr_tf = b["tf"], b["dirs"], b["atr"]
        i = len(dirs) - 1
        sct = int(tf["close_t"][i])
        if now_ms - sct > min(b["span_ms"], 90_000) or now_ms < sct:
            continue
        last_sig = int(storage.kv_get(conn, f"hl_tn_last_sig_t_{coin}", "0") or 0)
        if sct <= last_sig:
            continue
        d_sig = int(dirs[i])
        if d_sig == 0:
            continue
        if not direction_allows(d_sig, m.get("direction", "both")):
            storage.kv_set(conn, f"hl_tn_last_sig_t_{coin}", str(sct))
            continue

        side_str = "BUY" if d_sig > 0 else "SELL"
        sdec = sz_map[coin]
        lev = float(effective_leverage(m.get("leverage", hl["leverage"]), hl["max_leverage"], max_lev_map.get(coin, 10)))
        stop_frac = stop_frac_at(m["stop"], i, atr_tf, tf["c"], gate_min_stop=float(hl.get("min_stop_bps", 30.0)))
        stop_frac = min(stop_frac, 0.4 / lev)
        stop_frac = max(stop_frac, (float(hl.get("min_stop_bps", 30.0)) + 0.5) / 10000.0)
        tp_rr = float(m.get("tp_rr", hl.get("tp_rr_multiple", 2.0)))
        mode = m.get("entry_mode", hl.get("entry_mode", "maker"))
        maker_tp = bool(m.get("maker_tp", hl.get("maker_tp", True)))
        ttl_ms = int(float(m.get("maker_entry_ttl_sec", hl.get("maker_entry_ttl_sec", 45))) * 1000)

        try:
            bid, ask, spread_bps = best_book_prices(info, coin)
        except Exception:
            continue
        if spread_bps > float(m.get("max_spread_bps", hl.get("max_entry_spread_bps", 90.0))):
            continue
        if mode == "maker":
            limit_px = float(maker_touch_price(side_str, bid, ask, float(m.get("maker_offset_bps", hl.get("maker_offset_bps", 0.0))), sdec))
            ref_px = limit_px
        else:
            ref_px = ask if d_sig > 0 else bid
            limit_px = format_price(ref_px * (1.004 if d_sig > 0 else 0.996), sdec)
        if limit_px <= 0 or ref_px <= 0:
            continue

        size, notional, margin, risk_usd = size_for_mandate(ref_px, stop_frac, lev, hl, m, sdec, state["equity"])
        pyr = pyramid_spec(m)
        if pyr:
            size = format_size(size * pyr["starter_frac"], sdec)
            notional = round(size * ref_px, 6)
            margin = round(notional / lev, 6)
            risk_usd = round(notional * stop_frac, 6)
            if notional < float(hl["min_order_notional_usd"]):
                continue
        sl_est, tp_est = build_brackets(ref_px, side_str, stop_frac, tp_rr, sdec)
        order = {"side": side_str, "price": limit_px, "size": size, "sl_price": sl_est, "leverage": lev, "margin_mode": "isolated"}
        risk_cfg = mandate_risk_cfg(hl, m)
        dec = evaluate_perp_order(order, dict(state, open_positions=len(pos_map)), risk_cfg, halted=False)
        storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_SIGNAL", f"{side_str} [{m.get('label', '')[:24]}] -> {dec.reason}", f"px={limit_px} sz={size} sl={sl_est} tp={tp_est} st={stop_frac*10000:.0f}bp tpR={tp_rr:g} lev={lev:g}x")
        if not dec.ok or size <= 0:
            storage.kv_set(conn, f"hl_tn_last_sig_t_{coin}", str(sct))
            continue

        if int(storage.kv_get(conn, f"hl_tn_lev_set_{coin}", "0") or 0) != int(lev):
            lev_res = aex.update_leverage(int(round(lev)), coin, is_cross=False)
            if lev_res.get("status") != "ok":
                storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_SKIP", "leverage_update_failed", str(lev_res)[:140])
                continue
            storage.kv_set(conn, f"hl_tn_lev_set_{coin}", str(int(lev)))

        tif = "Alo" if mode == "maker" else "Ioc"
        res = aex.order(coin, d_sig > 0, size, limit_px, {"limit": {"tif": tif}}, reduce_only=False)
        statuses = (res.get("response", {}).get("data", {}) or {}).get("statuses", []) if isinstance(res, dict) and res.get("status") == "ok" else []
        st0 = statuses[0] if statuses and isinstance(statuses[0], dict) else {}
        filled = st0.get("filled")
        resting = st0.get("resting")
        if filled and float(filled.get("totalSz", 0)) > 0:
            storage.kv_set(conn, f"hl_tn_last_sig_t_{coin}", str(sct))
            time.sleep(0.4)
            pos_now = _exchange_positions(info, master).get(coin)
            if pos_now:
                _adopt_and_bracket(conn, aex, info, master, coin, pos_now, sdec, stop_frac, tp_rr, lev, maker_tp, m.get("label", coin), entry_oid=filled.get("oid"))
                pos_map = _exchange_positions(info, master)
                actions.append(f"opened_{side_str}_{coin}")
        elif resting and resting.get("oid") is not None:
            storage.kv_set(conn, f"hl_tn_last_sig_t_{coin}", str(sct))
            conn.execute(
                """INSERT INTO hl_testnet_pending
                   (coin, side, size, limit_px, stop_frac, tp_rr, leverage, oid, strategy, placed_ts_ms, ttl_ms, signal_t, status, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?, 'PENDING', ?)""",
                (coin, side_str, size, limit_px, stop_frac, tp_rr, lev, str(resting["oid"]), m.get("label", coin), now_ms, ttl_ms, sct, utc_iso()),
            )
            conn.commit()
            actions.append(f"resting_{side_str}_{coin}")
        else:
            last_err_log = float(storage.kv_get(conn, f"hl_tn_alo_err_ts_{coin}", "0") or 0)
            if now_ms - last_err_log > 120_000:
                storage.log_signal(conn, HALT_MODULE, coin, "HL_TN_ENTRY_MISS", f"{mode} reject/miss", str(res)[:180])
                storage.kv_set(conn, f"hl_tn_alo_err_ts_{coin}", str(now_ms))

    return ("; ".join(actions) if actions else f"scanning_open={len(pos_map)}") + f"_dd=${max(0.0, state['peak_equity']-state['equity']):.2f}"


class _HlTickTimeout(BaseException):
    pass


def run_loop():
    import threading
    from . import hl_shadow_lab
    hl = load_config().get("hyperliquid_testnet", {})
    interval = int(hl.get("poll_interval_sec", 30))
    tick_budget = float(hl.get("tick_timeout_sec", 180) or 180)
    use_alarm = threading.current_thread() is threading.main_thread() and hasattr(signal, "setitimer")

    def _on_alarm(_a, _b):
        raise _HlTickTimeout(f"tick exceeded {tick_budget:.0f}s wall-clock budget")

    if use_alarm:
        signal.signal(signal.SIGALRM, _on_alarm)
    print(f"HL TESTNET mandate loop starting: url={TESTNET_URL} ($0 real, isolated, maker-first, per-pair mandates={len(hl.get('mandates') or {})}, daily_lim={hl.get('daily_loss_limit_usd')}, max_dd={hl.get('max_drawdown_usd')}, every {interval}s).", flush=True)
    stopping = False

    def _sig(_a, _b):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    errors = 0
    while not stopping:
        conn = storage.connect()
        try:
            if use_alarm:
                signal.setitimer(signal.ITIMER_REAL, tick_budget)
            try:
                r = tick_hl_testnet(conn)
            finally:
                if use_alarm:
                    signal.setitimer(signal.ITIMER_REAL, 0)
            errors = 0
            print(f"[{time.strftime('%H:%M:%S')}] hl-testnet tick: {r}", flush=True)
        except _HlTickTimeout as e:
            errors += 1
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"[{time.strftime('%H:%M:%S')}] hl-testnet TICK TIMEOUT ({errors}): {e}", flush=True)
        except Exception as e:
            errors += 1
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"[{time.strftime('%H:%M:%S')}] hl-testnet tick ERROR ({errors}): {type(e).__name__}: {e}", flush=True)
            try:
                storage.log_signal(conn, HALT_MODULE, None, "HL_TN_ERR", f"{type(e).__name__}: {str(e)[:160]}", "")
            except Exception:
                pass
        try:
            if use_alarm:
                signal.setitimer(signal.ITIMER_REAL, tick_budget)
            try:
                sh = hl_shadow_lab.shadow_tick(conn)
            finally:
                if use_alarm:
                    signal.setitimer(signal.ITIMER_REAL, 0)
            if sh:
                print(f"[{time.strftime('%H:%M:%S')}] shadow: {sh}", flush=True)
        except _HlTickTimeout as e:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"[{time.strftime('%H:%M:%S')}] shadow TICK TIMEOUT: {e}", flush=True)
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"[{time.strftime('%H:%M:%S')}] shadow tick ERROR: {type(e).__name__}: {str(e)[:160]}", flush=True)
        finally:
            if use_alarm:
                signal.setitimer(signal.ITIMER_REAL, 0)
            conn.close()
        if stopping:
            break
        deadline = time.time() + interval
        while time.time() < deadline and not stopping:
            time.sleep(0.5)
    print("HL TESTNET loop stopped cleanly (open positions stay protected by exchange SL/TP).", flush=True)


if __name__ == "__main__":
    run_loop()
