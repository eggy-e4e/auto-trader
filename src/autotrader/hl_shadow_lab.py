"""Mainnet-price shadow forward lab (read-only Info + public Binance REST; $0 real money, no Exchange keys).

Runs directional sleeves and a delta-neutral HL-vs-Binance funding-differential carry
sleeve alongside the live testnet mandate loop. Uses real mainnet books, 1m SL-first
bracket checks, maker touch penetration, maker/taker fees, and exact funding events.
"""
import json
import time
import urllib.parse
import urllib.request

from hyperliquid.info import Info

from . import storage
from .config import load_config
from .hl_portfolio import (
    candles_to_tf, compute_signal_series, direction_allows, interval_for,
    maker_touch_price, mandate_risk_cfg, size_for_mandate, stop_frac_at,
)
from .live_hl_testnet import build_brackets, effective_leverage, format_price, format_size
from .util import utc_iso

MAINNET_INFO_URL = "https://api.hyperliquid.xyz"
BINANCE_FAPI = "https://fapi.binance.com"
HL_TAKER_FEE = 0.00045
HL_MAKER_FEE = 0.00015
HL_SLIP_BPS = 1.0
BN_TAKER_FEE = 0.0005
BN_SLIP_BPS = 1.0
MAKER_PEN = 0.5 / 10000.0

SCHEMA_SHADOW = """
CREATE TABLE IF NOT EXISTS hl_shadow_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sleeve TEXT NOT NULL,
    pos_key TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'dir',
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    size REAL NOT NULL,
    entry_price REAL NOT NULL,
    entry_price_2 REAL,
    sl_price REAL,
    tp_price REAL,
    leverage REAL NOT NULL,
    margin REAL NOT NULL,
    risk_usd REAL NOT NULL,
    strategy TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    open_ts_ms INTEGER NOT NULL,
    mark_price REAL,
    mark_price_2 REAL,
    upnl REAL DEFAULT 0,
    funding_paid REAL DEFAULT 0,
    fees REAL DEFAULT 0,
    last_funding_ts_ms INTEGER DEFAULT 0,
    last_bn_funding_ts_ms INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN',
    closed_at TEXT,
    exit_price REAL,
    pnl REAL,
    close_reason TEXT,
    extra_json TEXT DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_hl_sh_pos_open ON hl_shadow_positions(sleeve, pos_key) WHERE status='OPEN';
CREATE INDEX IF NOT EXISTS idx_hl_sh_closed_sleeve ON hl_shadow_positions(sleeve, status);
CREATE TABLE IF NOT EXISTS hl_shadow_pending (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sleeve TEXT NOT NULL,
    pos_key TEXT NOT NULL,
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    size REAL NOT NULL,
    limit_px REAL NOT NULL,
    stop_frac REAL NOT NULL,
    tp_rr REAL NOT NULL,
    leverage REAL NOT NULL,
    risk_usd REAL NOT NULL,
    margin REAL NOT NULL,
    ttl_ms INTEGER NOT NULL,
    placed_ts_ms INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    extra_json TEXT DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'PENDING'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_hl_sh_pen_open ON hl_shadow_pending(sleeve, pos_key) WHERE status='PENDING';
"""

_SH = {
    "info": None,
    "sz_map": None,
    "sz_ts": 0.0,
    "mid_cache": {"ts": 0.0, "data": {}},
    "hl_ctx": {"ts": 0.0, "rates": {}},
    "fund_fetch": {},
    "bn_cache": {},
}


def ensure_shadow_tables(conn):
    conn.executescript(SCHEMA_SHADOW)
    conn.commit()


def _main_info():
    if _SH["info"] is None:
        _SH["info"] = Info(MAINNET_INFO_URL, skip_ws=True)
    return _SH["info"]


def _sz_map(info):
    if _SH["sz_map"] is None or time.time() - _SH["sz_ts"] > 3600.0:
        meta = info.meta()
        _SH["sz_map"] = {u["name"]: int(u["szDecimals"]) for u in meta["universe"]}
        _SH["sz_ts"] = time.time()
    return _SH["sz_map"]


def _mids(info):
    now = time.time()
    if now - _SH["mid_cache"]["ts"] > 10.0 or not _SH["mid_cache"]["data"]:
        _SH["mid_cache"] = {"ts": now, "data": {k: float(v) for k, v in info.all_mids().items()}}
    return _SH["mid_cache"]["data"]


def _hl_hourly_rates(info):
    if time.time() - _SH["hl_ctx"]["ts"] > 60.0 or not _SH["hl_ctx"]["rates"]:
        meta, ctxs = info.meta_and_asset_ctxs()
        rates = {u["name"]: float(c.get("funding") or 0.0) for u, c in zip(meta["universe"], ctxs)}
        _SH["hl_ctx"] = {"ts": time.time(), "rates": rates}
    return _SH["hl_ctx"]["rates"]


def _bin_get(path, params, ttl=20.0):
    qs = urllib.parse.urlencode(params or {})
    url = f"{BINANCE_FAPI}{path}" + (f"?{qs}" if qs else "")
    now = time.time()
    ent = _SH["bn_cache"].get(url)
    if ent and now - ent["ts"] < ttl:
        return ent["data"]
    req = urllib.request.Request(url, headers={"User-Agent": "autotrader-shadow/1.0"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    _SH["bn_cache"][url] = {"ts": now, "data": data}
    return data


def _bn_symbol(coin):
    return f"{coin}USDT"


def _bn_funding_interval_h(coin):
    data = _bin_get("/fapi/v1/fundingRate", {"symbol": _bn_symbol(coin), "limit": 5}, ttl=600.0)
    if isinstance(data, list) and len(data) >= 2:
        t1, t2 = int(data[-2]["fundingTime"]), int(data[-1]["fundingTime"])
        hrs = round((t2 - t1) / 3_600_000.0)
        if hrs in (1, 2, 4, 8):
            return float(hrs)
    return 8.0


def _bn_hourly_rate(coin):
    pi = _bin_get("/fapi/v1/premiumIndex", {"symbol": _bn_symbol(coin)}, ttl=20.0)
    last_r = float(pi.get("lastFundingRate") or 0.0)
    return last_r / _bn_funding_interval_h(coin), float(pi.get("markPrice") or 0.0)


def _bn_touch(coin, side):
    bt = _bin_get("/fapi/v1/ticker/bookTicker", {"symbol": _bn_symbol(coin)}, ttl=5.0)
    bid, ask = float(bt.get("bidPrice") or 0.0), float(bt.get("askPrice") or 0.0)
    if side == "BUY":
        return ask, bid, ask
    return bid, ask, bid


def _hl_touch(info, coin, side):
    bk = info.l2_snapshot(coin)
    lv = bk.get("levels") or [[], []]
    bid = float(lv[0][0]["px"]) if lv and lv[0] else 0.0
    ask = float(lv[1][0]["px"]) if len(lv) > 1 and lv[1] else 0.0
    if side == "BUY":
        return ask, bid, ask
    return bid, ask, bid


def _extra(row):
    try:
        return json.loads(row["extra_json"] or "{}")
    except Exception:
        return {}


def _close_shadow_row(conn, row, now_ms, exit_px, exit_px_2, gross, extra_fee, close_reason):
    fees = float(row["fees"] or 0.0) + extra_fee
    fund = float(row["funding_paid"] or 0.0)
    pnl = round(gross - fees - fund, 6)
    conn.execute(
        """UPDATE hl_shadow_positions
           SET status='CLOSED', closed_at=?, exit_price=?, mark_price_2=?, upnl=?, fees=?, pnl=?, close_reason=?
           WHERE id=?""",
        (utc_iso(), exit_px, exit_px_2 if exit_px_2 is not None else row["mark_price_2"], round(gross, 6), fees, pnl, close_reason, row["id"]),
    )
    return pnl


def _insert_dir_position(conn, sleeve, pos_key, coin, side, size, entry_px, sl_px, tp_px, lev, margin, risk_usd, strategy, maker_tp, entry_is_maker, now_ms, extra_cfg=None):
    entry_fee = size * entry_px * (HL_MAKER_FEE if entry_is_maker else HL_TAKER_FEE)
    exd = dict(extra_cfg or {})
    exd["maker_tp"] = bool(maker_tp)
    exd["checked_min_ms"] = ((now_ms // 60_000) + 1) * 60_000
    cols = ("sleeve, pos_key, kind, coin, side, size, entry_price, sl_price, tp_price, leverage, margin, risk_usd, "
            "strategy, opened_at, open_ts_ms, mark_price, upnl, funding_paid, fees, last_funding_ts_ms, status, extra_json")
    vals = (sleeve, pos_key, "dir", coin, side, size, entry_px, sl_px, tp_px, lev, margin, risk_usd,
            strategy, utc_iso(), now_ms, entry_px, 0.0, 0.0, entry_fee, now_ms, "OPEN", json.dumps(exd))
    sql = f"INSERT INTO hl_shadow_positions ({cols}) VALUES ({', '.join(['?'] * len(vals))})"
    cur = conn.execute(sql, vals)
    conn.commit()
    return cur.lastrowid


def _manage_dir_row(conn, info, row, now_ms, mids, candle_cache, hl_rates):
    coin = row["coin"]
    side = row["side"]
    sgn = 1 if side == "BUY" else -1
    size = float(row["size"])
    ep = float(row["entry_price"])
    sl = float(row["sl_price"]) if row["sl_price"] else None
    tp = float(row["tp_price"]) if row["tp_price"] else None
    ex = _extra(row)
    maker_tp = bool(ex.get("maker_tp", True))

    if now_ms - int(_SH["fund_fetch"].get(row["id"], 0)) > 120_000:
        _SH["fund_fetch"][row["id"]] = now_ms
        try:
            last_ft = int(row["last_funding_ts_ms"] or row["open_ts_ms"])
            evs = info.funding_history(coin, last_ft, now_ms)
            fund_add = 0.0
            new_last = last_ft
            for ev in evs:
                ft = int(ev["time"])
                if ft > last_ft and ft <= now_ms:
                    fund_add += sgn * float(ev["fundingRate"]) * size * ep
                    new_last = max(new_last, ft)
            if fund_add != 0.0 or new_last != last_ft:
                row["funding_paid"] = float(row["funding_paid"] or 0.0) + fund_add
                row["last_funding_ts_ms"] = new_last
                conn.execute("UPDATE hl_shadow_positions SET funding_paid=?, last_funding_ts_ms=? WHERE id=?",
                             (row["funding_paid"], new_last, row["id"]))
        except Exception:
            pass

    mark = float(mids.get(coin) or ep)
    gross = size * (mark - ep) * sgn
    exit_info = None

    checked_min = int(ex.get("checked_min_ms") or ((int(row["open_ts_ms"]) // 60_000) + 1) * 60_000)
    if sl is not None and tp is not None:
        ckey = (coin, checked_min)
        cs = candle_cache.get(ckey)
        if cs is None:
            cs = info.candles_snapshot(coin, "1m", checked_min, now_ms)
            candle_cache[ckey] = cs
        closed_bars = sorted([c for c in cs if int(c["t"]) >= checked_min and int(c["t"]) + 60_000 <= now_ms], key=lambda c: int(c["t"]))
        max_done_t = None
        for c in closed_bars:
            hi, lo = float(c["h"]), float(c["l"])
            if side == "BUY":
                if lo <= sl:
                    exit_info = (sl * (1 - HL_SLIP_BPS / 10000.0), HL_TAKER_FEE, "stop_loss")
                    break
                if hi >= tp:
                    exit_info = (tp if maker_tp else tp * (1 - HL_SLIP_BPS / 10000.0), HL_MAKER_FEE if maker_tp else HL_TAKER_FEE, "take_profit")
                    break
            else:
                if hi >= sl:
                    exit_info = (sl * (1 + HL_SLIP_BPS / 10000.0), HL_TAKER_FEE, "stop_loss")
                    break
                if lo <= tp:
                    exit_info = (tp if maker_tp else tp * (1 + HL_SLIP_BPS / 10000.0), HL_MAKER_FEE if maker_tp else HL_TAKER_FEE, "take_profit")
                    break
            max_done_t = int(c["t"])
        if not exit_info:
            if closed_bars and max_done_t is not None:
                ex["checked_min_ms"] = max_done_t + 60_000
            # Live touch check on current mainnet mid (for bar currently forming)
            if side == "BUY":
                if mark <= sl:
                    exit_info = (sl * (1 - HL_SLIP_BPS / 10000.0), HL_TAKER_FEE, "stop_loss")
                elif mark >= tp:
                    exit_info = (tp, HL_MAKER_FEE if maker_tp else HL_TAKER_FEE, "take_profit")
            else:
                if mark >= sl:
                    exit_info = (sl * (1 + HL_SLIP_BPS / 10000.0), HL_TAKER_FEE, "stop_loss")
                elif mark <= tp:
                    exit_info = (tp, HL_MAKER_FEE if maker_tp else HL_TAKER_FEE, "take_profit")

    if not exit_info:
        # Signal-flip / time-stop exits evaluated by caller-supplied extra config
        sinfo = ex.get("exit_cfg") or {}
        ts_min = sinfo.get("time_stop_min")
        if ts_min and (now_ms - int(row["open_ts_ms"])) >= float(ts_min) * 60_000:
            px = mark * (1 - HL_SLIP_BPS / 10000.0) if side == "BUY" else mark * (1 + HL_SLIP_BPS / 10000.0)
            exit_info = (px, HL_TAKER_FEE, "time_stop")

    if exit_info:
        xp, fee_rate, reason = exit_info
        gross_exit = size * (xp - ep) * sgn
        pnl = _close_shadow_row(conn, row, now_ms, xp, None, gross_exit, size * xp * fee_rate, reason)
        cd_min = float(ex.get("cooldown_min", 10) or 0)
        storage.kv_set(conn, f"hl_sh_cd_{row['sleeve']}_{row['pos_key']}", str(time.time() + cd_min * 60.0))
        storage.log_signal(conn, "hl_shadow", coin, "HL_SH_CLOSE", f"{reason} [{row['sleeve']}]", f"{side} entry={ep:.4f} exit={xp:.4f} pnl=${pnl:+.3f} (net of funding/fees)")
        conn.commit()
        return False

    upnl = round(gross, 6)
    conn.execute("UPDATE hl_shadow_positions SET mark_price=?, upnl=?, extra_json=? WHERE id=?",
                 (mark, upnl, json.dumps(ex), row["id"]))
    return True


def _manage_carry_row(conn, info, row, now_ms, mids):
    coin = row["coin"]
    ex = _extra(row)
    sgn_hl = 1 if ex.get("hl_dir") == "BUY" else -1
    sgn_bn = 1 if ex.get("bn_dir") == "BUY" else -1
    size = float(row["size"])
    ep_hl = float(row["entry_price"])
    ep_bn = float(row["entry_price_2"] or ep_hl)

    hl_mark = float(mids.get(coin) or ep_hl)
    try:
        hl_hr = _hl_hourly_rates(info).get(coin, 0.0)
        bn_hr, bn_mark = _bn_hourly_rate(coin)
        if bn_mark <= 0:
            bn_mark = hl_mark
    except Exception:
        hl_hr = float(ex.get("last_hl_hr", 0.0) or 0.0)
        bn_hr = float(ex.get("last_bn_hr", 0.0) or 0.0)
        bn_mark = float(row["mark_price_2"] or ep_bn)

    ex["last_hl_hr"] = hl_hr
    ex["last_bn_hr"] = bn_hr
    income_apr = (-sgn_hl * hl_hr - sgn_bn * bn_hr) * 24.0 * 365.0
    ex["income_apr"] = round(income_apr, 4)

    if now_ms - int(_SH["fund_fetch"].get(("c", row["id"]), 0)) > 120_000:
        _SH["fund_fetch"][("c", row["id"])] = now_ms
        try:
            last_ft = int(row["last_funding_ts_ms"] or row["open_ts_ms"])
            evs = info.funding_history(coin, last_ft, now_ms)
            fund_add = 0.0
            new_last = last_ft
            for ev in evs:
                ft = int(ev["time"])
                if ft > last_ft and ft <= now_ms:
                    fund_add += sgn_hl * float(ev["fundingRate"]) * size * ep_hl
                    new_last = max(new_last, ft)
            row["funding_paid"] = float(row["funding_paid"] or 0.0) + fund_add
            row["last_funding_ts_ms"] = new_last

            last_bn = int(row["last_bn_funding_ts_ms"] or row["open_ts_ms"])
            b_ev = _bin_get("/fapi/v1/fundingRate", {"symbol": _bn_symbol(coin), "startTime": last_bn + 1, "endTime": now_ms, "limit": 1000}, ttl=1.0)
            new_bn_last = last_bn
            if isinstance(b_ev, list):
                for be in b_ev:
                    ftime = int(be["fundingTime"])
                    if ftime > last_bn:
                        rate = float(be["fundingRate"])
                        row["funding_paid"] += sgn_bn * rate * size * ep_bn
                        new_bn_last = max(new_bn_last, ftime)
            row["last_bn_funding_ts_ms"] = new_bn_last
            conn.execute("UPDATE hl_shadow_positions SET funding_paid=?, last_funding_ts_ms=?, last_bn_funding_ts_ms=? WHERE id=?",
                         (row["funding_paid"], row["last_funding_ts_ms"], new_bn_last, row["id"]))
        except Exception:
            pass

    upnl_hl = size * (hl_mark - ep_hl) * sgn_hl
    upnl_bn = size * (bn_mark - ep_bn) * sgn_bn
    upnl = upnl_hl + upnl_bn
    held_h = (now_ms - int(row["open_ts_ms"])) / 3_600_000.0
    net_val = upnl - float(row["funding_paid"] or 0.0) - float(row["fees"] or 0.0)

    reason = None
    if held_h >= float(ex.get("max_hold_h", 96.0)):
        reason = "max_hold"
    elif held_h >= float(ex.get("min_hold_h", 4.0)) and income_apr < float(ex.get("exit_apr", 0.08)):
        reason = "funding_decay"
    elif net_val < -float(ex.get("max_basis_loss_usd", 2.0)):
        reason = "basis_stop"

    if reason:
        _, _, hl_bid_close = _hl_touch(info, coin, "SELL" if sgn_hl > 0 else "BUY")
        try:
            _, _, bn_px_close = _bn_touch(coin, "SELL" if sgn_bn > 0 else "BUY")
        except Exception:
            bn_px_close = bn_mark
        hl_close_px = (hl_bid_close or hl_mark)
        bn_close_px = bn_px_close or bn_mark
        g_hl = size * (hl_close_px - ep_hl) * sgn_hl
        g_bn = size * (bn_close_px - ep_bn) * sgn_bn
        exit_fees = size * hl_close_px * HL_TAKER_FEE + size * bn_close_px * BN_TAKER_FEE
        pnl = _close_shadow_row(conn, row, now_ms, hl_close_px, bn_close_px, g_hl + g_bn, exit_fees, reason)
        conn.execute("UPDATE hl_shadow_positions SET mark_price=?, mark_price_2=? WHERE id=?", (hl_close_px, bn_close_px, row["id"]))
        cd_min = float(ex.get("cooldown_min", 60) or 60)
        storage.kv_set(conn, f"hl_sh_cd_{row['sleeve']}_{row['pos_key']}", str(time.time() + cd_min * 60.0))
        storage.log_signal(conn, "hl_shadow", coin, "HL_SH_CLOSE", f"carry {reason} [{row['sleeve']}]", f"pnl=${pnl:+.3f} funding_paid=${float(row['funding_paid'] or 0):.3f} apr={income_apr*100:.1f}%")
        conn.commit()
        return False

    conn.execute("UPDATE hl_shadow_positions SET mark_price=?, mark_price_2=?, upnl=?, extra_json=? WHERE id=?",
                 (hl_mark, bn_mark, round(upnl, 6), json.dumps(ex), row["id"]))
    return True


def _process_shadow_pending(conn, info, rows, now_ms, mids, sz_map):
    touched_sleeves = set()
    for p in rows:
        coin = p["coin"]
        ex = _extra(p)
        pen_bars = info.candles_snapshot(coin, "1m", int(p["placed_ts_ms"]), now_ms)
        pen_bars = sorted([c for c in pen_bars if int(c["t"]) >= int(p["placed_ts_ms"]) and int(c["t"]) + 60_000 <= now_ms], key=lambda c: int(c["t"]))
        is_buy = p["side"] == "BUY"
        limit_px = float(p["limit_px"])
        filled = any((float(c["l"]) <= limit_px * (1 - MAKER_PEN)) if is_buy else (float(c["h"]) >= limit_px * (1 + MAKER_PEN)) for c in pen_bars)
        mid = float(mids.get(coin) or limit_px)
        if not filled and now_ms - int(p["placed_ts_ms"]) < 60_000:
            # live touch penetration check on current mid
            filled = (mid <= limit_px * (1 - MAKER_PEN)) if is_buy else (mid >= limit_px * (1 + MAKER_PEN))
        if filled:
            stop_frac = float(p["stop_frac"])
            sl_px, tp_px = build_brackets(limit_px, p["side"], stop_frac, float(p["tp_rr"]), sz_map.get(coin, 2))
            ex_cfg = ex.get("exit_cfg") or {}
            _insert_dir_position(conn, p["sleeve"], p["pos_key"], coin, p["side"], float(p["size"]), limit_px, sl_px, tp_px,
                                 float(p["leverage"]), float(p["margin"]), float(p["risk_usd"]), p["strategy"], True, True, now_ms,
                                 extra_cfg=dict(ex_cfg, exit_cfg=ex_cfg))
            conn.execute("UPDATE hl_shadow_pending SET status='FILLED' WHERE id=?", (p["id"],))
            conn.commit()
            touched_sleeves.add(p["sleeve"])
            storage.log_signal(conn, "hl_shadow", coin, "HL_SH_OPEN", f"maker fill [{p['sleeve']}]", f"{p['side']} {p['size']} @ {limit_px} tp={tp_px} sl={sl_px}")
        elif now_ms - int(p["placed_ts_ms"]) >= int(p["ttl_ms"]):
            conn.execute("UPDATE hl_shadow_pending SET status='CANCELLED' WHERE id=?", (p["id"],))
            conn.commit()
    return touched_sleeves


def _shadow_risk_base(hl_cfg, virtual_cap):
    return {
        "virtual_capital_usd": virtual_cap,
        "paper_capital_usd": virtual_cap,
        "risk_per_trade_usd": 1.2,
        "max_risk_per_trade_usd": 2.5,
        "max_margin_per_position_usd": 30.0,
        "min_order_notional_usd": 10.0,
        "leverage": 5.0,
        "max_leverage": 10.0,
        "min_stop_bps": 30.0,
        "risk_equity_frac": 1.0,
        "max_margin_equity_frac": 0.0,
        "margin_mode": "isolated",
        "max_open_positions": 0,
        "daily_loss_limit_usd": 0.0,
        "max_drawdown_usd": 0.0,
    }


def _sleeve_coin_specs(hl_cfg, sl):
    if sl.get("kind") == "mirror":
        out = []
        for coin, m in (hl_cfg.get("mandates") or {}).items():
            d = dict(m)
            d["_sleeve_mandate"] = True
            out.append((coin, d))
        return out
    return [(c, sl) for c in (sl.get("coins") or [])]


def shadow_tick(conn):
    hl_cfg = load_config().get("hyperliquid_testnet", {})
    sleeves = hl_cfg.get("shadow_sleeves") or []
    if not sleeves:
        return ""
    ensure_shadow_tables(conn)
    info = _main_info()
    sz_map = _sz_map(info)
    now_ms = int(time.time() * 1000)
    mids = _mids(info)
    candle_cache = {}

    open_rows = conn.execute("SELECT * FROM hl_shadow_positions WHERE status='OPEN'").fetchall()
    still_open = []
    for r in open_rows:
        coin = r["coin"]
        if r["kind"] == "carry":
            if _manage_carry_row(conn, info, r, now_ms, mids):
                still_open.append(r)
        else:
            ex = _extra(r)
            # Bot flip exit checked with closed tf signal before bracket/live management
            if ex.get("exit_flip"):
                tf_min = int(ex.get("tf_min") or 15)
                raw = info.candles_snapshot(coin, interval_for(tf_min), now_ms - (max(150, int(ex.get("slow", 48)) * 4 + 40)) * tf_min * 60_000, now_ms)
                tf = candles_to_tf(raw, tf_min, now_ms)
                if len(tf["c"]) >= 60:
                    dirs, _ = compute_signal_series(tf, ex["sig_kind"], ex["params"])
                    i = len(dirs) - 1
                    sct = int(tf["close_t"][i])
                    d_now = int(dirs[i])
                    long_pos = r["side"] == "BUY"
                    if sct > int(r["open_ts_ms"]) and ((long_pos and d_now < 0) or ((not long_pos) and d_now > 0)):
                        ep, side = float(r["entry_price"]), r["side"]
                        sgn = 1 if side == "BUY" else -1
                        mark = float(mids.get(coin) or ep)
                        xp = mark * (1 - HL_SLIP_BPS / 10000.0) if side == "BUY" else mark * (1 + HL_SLIP_BPS / 10000.0)
                        pnl = _close_shadow_row(conn, r, now_ms, xp, None, float(r["size"]) * (xp - ep) * sgn, float(r["size"]) * xp * HL_TAKER_FEE, "signal_flip")
                        storage.kv_set(conn, f"hl_sh_cd_{r['sleeve']}_{r['pos_key']}", str(time.time() + float(ex.get("cooldown_min", 0) or 0) * 60.0))
                        storage.log_signal(conn, "hl_shadow", coin, "HL_SH_CLOSE", f"signal_flip [{r['sleeve']}]", f"pnl=${pnl:+.3f}")
                        conn.commit()
                        continue
            if _manage_dir_row(conn, info, r, now_ms, mids, candle_cache, {}):
                still_open.append(r)

    pend_rows = conn.execute("SELECT * FROM hl_shadow_pending WHERE status='PENDING'").fetchall()
    _process_shadow_pending(conn, info, pend_rows, now_ms, mids, sz_map)

    conn.commit()
    open_rows = conn.execute("SELECT * FROM hl_shadow_positions WHERE status='OPEN'").fetchall()
    pend_rows = conn.execute("SELECT * FROM hl_shadow_pending WHERE status='PENDING'").fetchall()
    open_keys = {(r["sleeve"], r["pos_key"]) for r in open_rows}
    pend_keys = {(r["sleeve"], r["pos_key"]) for r in pend_rows}
    sleeve_open_cnt = {}
    for r in open_rows:
        sleeve_open_cnt[r["sleeve"]] = sleeve_open_cnt.get(r["sleeve"], 0) + 1

    tf_cache = {}
    book_cache = {}

    for sl in sleeves:
        sid = sl["id"]
        max_pos = int(sl.get("max_positions", 3) or 3)
        if sl.get("kind") == "funding_carry":
            try:
                best_apr = -1.0
                hl_rates_map = _hl_hourly_rates(info)
                for cc in (sl.get("coins") or []):
                    if hl_rates_map.get(cc) is None:
                        continue
                    bn_r, _ = _bn_hourly_rate(cc)
                    sp = abs((bn_r - hl_rates_map[cc]) * 24.0 * 365.0)
                    if sp > best_apr:
                        best_apr = sp
                storage.kv_set(conn, f"hl_sh_best_apr_{sid}", f"{best_apr:.4f}")
            except Exception:
                pass
            if sleeve_open_cnt.get(sid, 0) >= max_pos:
                continue
            for coin in (sl.get("coins") or []):
                if sleeve_open_cnt.get(sid, 0) >= max_pos:
                    break
                if (sid, coin) in open_keys or (sid, coin) in pend_keys:
                    continue
                if time.time() < float(storage.kv_get(conn, f"hl_sh_cd_{sid}_{coin}", "0") or 0):
                    continue
                try:
                    hl_hr = _hl_hourly_rates(info).get(coin)
                    if hl_hr is None:
                        continue
                    bn_hr, _ = _bn_hourly_rate(coin)
                    income_hl_long = (bn_hr - hl_hr) * 24.0 * 365.0
                    hl_dir = "BUY" if income_hl_long >= 0 else "SELL"
                    bn_dir = "SELL" if hl_dir == "BUY" else "BUY"
                    sgn_hl = 1 if hl_dir == "BUY" else -1
                    sgn_bn = 1 if bn_dir == "BUY" else -1
                    chosen_apr = (-sgn_hl * hl_hr - sgn_bn * bn_hr) * 24.0 * 365.0
                    if chosen_apr < float(sl.get("min_apr", 0.35)):
                        continue
                    sdec = sz_map.get(coin, 2)
                    hl_ask_or_bid = _hl_touch(info, coin, hl_dir)[0]
                    bn_ask_or_bid = _bn_touch(coin, bn_dir)[0]
                    if hl_ask_or_bid <= 0 or bn_ask_or_bid <= 0:
                        continue
                    lev = float(sl.get("leverage", 3))
                    notional_target = float(sl.get("notional_per_leg_usd", 40.0))
                    qty = format_size(notional_target / hl_ask_or_bid, sdec)
                    if qty <= 0 or qty * hl_ask_or_bid < 10.5 or qty * bn_ask_or_bid < 5.5:
                        continue
                    entry_fee = qty * hl_ask_or_bid * HL_TAKER_FEE + qty * bn_ask_or_bid * BN_TAKER_FEE
                    margin = qty * (hl_ask_or_bid + bn_ask_or_bid) / (2.0 * lev)
                    ex = json.dumps({
                        "hl_dir": hl_dir, "bn_dir": bn_dir, "income_apr": round(chosen_apr, 4),
                        "min_hold_h": sl.get("min_hold_h", 4), "max_hold_h": sl.get("max_hold_h", 96),
                        "min_apr": sl.get("min_apr", 0.35), "exit_apr": sl.get("exit_apr", 0.08),
                        "max_basis_loss_usd": sl.get("max_basis_loss_usd", 2.0), "cooldown_min": sl.get("cooldown_min", 60),
                    })
                    cols = ("sleeve, pos_key, kind, coin, side, size, entry_price, entry_price_2, sl_price, tp_price, "
                            "leverage, margin, risk_usd, strategy, opened_at, open_ts_ms, mark_price, mark_price_2, upnl, "
                            "funding_paid, fees, last_funding_ts_ms, last_bn_funding_ts_ms, status, extra_json")
                    vals = (sid, coin, "carry", coin, "CARRY", qty, hl_ask_or_bid, bn_ask_or_bid, None, None,
                            lev, round(margin, 4), round(qty * hl_ask_or_bid * 0.02, 4), sl.get("label", sid), utc_iso(), now_ms,
                            hl_ask_or_bid, bn_ask_or_bid, 0.0, 0.0, entry_fee, now_ms, now_ms, "OPEN", ex)
                    conn.execute(f"INSERT INTO hl_shadow_positions ({cols}) VALUES ({', '.join(['?'] * len(vals))})", vals)
                    conn.commit()
                    sleeve_open_cnt[sid] = sleeve_open_cnt.get(sid, 0) + 1
                    open_keys.add((sid, coin))
                    storage.log_signal(conn, "hl_shadow", coin, "HL_SH_OPEN", f"carry HL {hl_dir}/BN {bn_dir} [{sid}]", f"qty={qty} APR_est={chosen_apr*100:.1f}% hl={hl_ask_or_bid} bn={bn_ask_or_bid}")
                except Exception as e:
                    storage.log_signal(conn, "hl_shadow", coin, "HL_SH_CARRY_ERR", str(e)[:100], "")
            continue

        for coin, m in _sleeve_coin_specs(hl_cfg, sl):
            if sleeve_open_cnt.get(sid, 0) >= max_pos:
                break
            pos_key = coin
            if (sid, pos_key) in open_keys or (sid, pos_key) in pend_keys:
                continue
            if time.time() < float(storage.kv_get(conn, f"hl_sh_cd_{sid}_{pos_key}", "0") or 0):
                continue
            tkey = (coin, int(m["tf_min"]), m["kind"], json.dumps(m["params"], sort_keys=True))
            ent = tf_cache.get(tkey)
            if ent is None or now_ms - ent["ts"] > 15_000:
                span_ms = int(m["tf_min"]) * 60_000
                need_bars = max(135, int(m["params"].get("slow", 48)) * 4 + 40, int(m["params"].get("lookback", 20)) * 3 + 40)
                raw = info.candles_snapshot(coin, interval_for(int(m["tf_min"])), now_ms - (need_bars + 8) * span_ms, now_ms)
                tf = candles_to_tf(raw, int(m["tf_min"]), now_ms)
                if len(tf["c"]) < max(60, int(m["params"].get("slow", 48)) + 25):
                    continue
                dirs, atr_tf = compute_signal_series(tf, m["kind"], m["params"])
                ent = {"ts": now_ms, "tf": tf, "dirs": dirs, "atr": atr_tf, "span_ms": span_ms}
                tf_cache[tkey] = ent
            tf, dirs, atr_tf = ent["tf"], ent["dirs"], ent["atr"]
            i = len(dirs) - 1
            sct = int(tf["close_t"][i])
            if now_ms - sct > min(ent["span_ms"], 120_000) or now_ms < sct:
                continue
            last_sig = int(storage.kv_get(conn, f"hl_sh_lastsig_{sid}_{coin}", "0") or 0)
            if sct <= last_sig:
                continue
            d_sig = int(dirs[i])
            if d_sig == 0:
                continue
            if not direction_allows(d_sig, m.get("direction", "both")):
                storage.kv_set(conn, f"hl_sh_lastsig_{sid}_{coin}", str(sct))
                continue

            sdec = sz_map.get(coin, 2)
            lev = float(effective_leverage(m.get("leverage", 5), 10, 10))
            stop_frac = stop_frac_at(m["stop"], i, atr_tf, tf["c"], gate_min_stop=30.0)
            stop_frac = min(stop_frac, 0.4 / lev)
            stop_frac = max(stop_frac, 0.00305)
            tp_rr = float(m.get("tp_rr", 2.0))
            mode = m.get("entry_mode", "maker")
            maker_tp = bool(m.get("maker_tp", True))

            bkey = (coin, mode)
            bk = book_cache.get(bkey)
            if bk is None or time.time() - bk["ts"] > 8.0:
                try:
                    ask, bid, _ = _hl_touch(info, coin, "BUY")
                    bk = {"ts": time.time(), "bid": bid, "ask": ask}
                    book_cache[bkey] = bk
                except Exception:
                    continue
            bid, ask = bk["bid"], bk["ask"]
            if bid <= 0 or ask <= 0 or (ask - bid) / ((ask + bid) / 2.0) * 10000.0 > 60.0:
                continue

            if mode == "maker":
                ref_px = float(maker_touch_price("BUY" if d_sig > 0 else "SELL", bid, ask, float(m.get("maker_offset_bps", 0.0)), sdec))
                limit_px = ref_px
            else:
                ref_px = (ask * (1 + HL_SLIP_BPS / 10000.0)) if d_sig > 0 else (bid * (1 - HL_SLIP_BPS / 10000.0))
                limit_px = ref_px

            vcap = float(sl.get("virtual_capital_usd", 120.0))
            rbase = _shadow_risk_base(hl_cfg, vcap)
            m_risk = dict(m, max_margin_usd=float(m.get("max_margin_usd", 25.0)), risk_usd=float(m.get("risk_usd", 1.2)), leverage=lev)
            size, notional, margin, risk_usd = size_for_mandate(ref_px, stop_frac, lev, rbase, m_risk, sdec, vcap)
            if size <= 0 or notional < 10.0:
                storage.kv_set(conn, f"hl_sh_lastsig_{sid}_{coin}", str(sct))
                continue

            ex_exit = {
                "exit_flip": bool(m.get("exit_flip", False)), "time_stop_min": m.get("time_stop_min"),
                "cooldown_min": m.get("cooldown_min", 10), "tf_min": int(m["tf_min"]),
                "sig_kind": m["kind"], "params": m["params"], "slow": int(m["params"].get("slow", 48)),
            }
            storage.kv_set(conn, f"hl_sh_lastsig_{sid}_{coin}", str(sct))
            side_str = "BUY" if d_sig > 0 else "SELL"
            if mode == "maker":
                ttl_ms = int(float(m.get("maker_entry_ttl_sec", 45)) * 1000)
                ex_p = json.dumps({"exit_cfg": ex_exit})
                cols = ("sleeve, pos_key, coin, side, size, limit_px, stop_frac, tp_rr, leverage, risk_usd, margin, "
                        "ttl_ms, placed_ts_ms, strategy, extra_json, status")
                vals = (sid, pos_key, coin, side_str, size, limit_px, stop_frac, tp_rr, lev, risk_usd, margin, ttl_ms, now_ms,
                        m.get("label", sl.get("label", sid)), ex_p, "PENDING")
                conn.execute(f"INSERT INTO hl_shadow_pending ({cols}) VALUES ({', '.join(['?'] * len(vals))})", vals)
                conn.commit()
                pend_keys.add((sid, pos_key))
            else:
                sl_px, tp_px = build_brackets(ref_px, side_str, stop_frac, tp_rr, sdec)
                _insert_dir_position(conn, sid, pos_key, coin, side_str, size, ref_px, sl_px, tp_px, lev, margin, risk_usd,
                                     m.get("label", sl.get("label", sid)), maker_tp, False, now_ms,
                                     extra_cfg=dict(ex_exit, exit_cfg=ex_exit))
                open_keys.add((sid, pos_key))
                sleeve_open_cnt[sid] = sleeve_open_cnt.get(sid, 0) + 1
                storage.log_signal(conn, "hl_shadow", coin, "HL_SH_OPEN", f"taker {side_str} [{sid}]", f"entry={ref_px:.4f} sl={sl_px} tp={tp_px} sz={size}")

    # Also persist exit_cfg on newly filled maker positions and carry rows cleanly
    tot = conn.execute("SELECT COUNT(*), COALESCE(SUM(pnl),0) FROM hl_shadow_positions WHERE status='CLOSED'").fetchone()
    open_cnt = conn.execute("SELECT COUNT(*) FROM hl_shadow_positions WHERE status='OPEN'").fetchone()[0]
    pend_cnt = conn.execute("SELECT COUNT(*) FROM hl_shadow_pending WHERE status='PENDING'").fetchone()[0]
    return f"open={open_cnt} pend={pend_cnt} closed={tot[0]} real=${float(tot[1] or 0):+.2f}"


def build_shadow_summary(conn):
    cfg = load_config().get("hyperliquid_testnet", {})
    sleeves = cfg.get("shadow_sleeves") or []
    ensure_shadow_tables(conn)
    now_s = time.time()
    out_sleeves = []
    tot_real = tot_upnl = tot_open = tot_pend = tot_closed = 0

    rows_open = conn.execute("SELECT * FROM hl_shadow_positions WHERE status='OPEN' ORDER BY id DESC").fetchall()
    rows_closed = conn.execute("SELECT sleeve, pnl FROM hl_shadow_positions WHERE status='CLOSED'").fetchall()
    pend_rows = conn.execute("SELECT sleeve FROM hl_shadow_pending WHERE status='PENDING'").fetchall()
    open_by_s = {}
    for r in rows_open:
        open_by_s.setdefault(r["sleeve"], []).append(r)
    closed_by_s = {}
    for r in rows_closed:
        closed_by_s.setdefault(r["sleeve"], []).append(float(r["pnl"] or 0.0))
    pend_by_s = {}
    for r in pend_rows:
        pend_by_s[r["sleeve"]] = pend_by_s.get(r["sleeve"], 0) + 1

    for sl in sleeves:
        sid = sl["id"]
        op = open_by_s.get(sid, [])
        cl = closed_by_s.get(sid, [])
        upnl = sum(float(r["upnl"] or 0.0) for r in op)
        real = sum(cl)
        wins = sum(1 for p in cl if p > 0)
        plist = []
        for r in op:
            ex = _extra(r)
            plist.append({
                "id": int(r["id"]),
                "coin": r["coin"],
                "kind": r["kind"],
                "side": r["side"],
                "size": round(float(r["size"]), 6),
                "entry_price": float(r["entry_price"]),
                "entry_price_2": float(r["entry_price_2"]) if r["entry_price_2"] is not None else None,
                "mark_price": float(r["mark_price"]) if r["mark_price"] is not None else float(r["entry_price"]),
                "sl_price": float(r["sl_price"]) if r["sl_price"] else None,
                "tp_price": float(r["tp_price"]) if r["tp_price"] else None,
                "leverage": float(r["leverage"]),
                "upnl": round(float(r["upnl"] or 0.0), 4),
                "funding": round(-float(r["funding_paid"] or 0.0), 4),
                "strategy": r["strategy"],
                "age_min": round(max(0.0, (now_s * 1000 - int(r["open_ts_ms"])) / 60_000.0), 1),
                "apr_pct": round(float(ex["income_apr"]) * 100.0, 2) if ex.get("income_apr") is not None else None,
                "hl_leg": ex.get("hl_dir"),
                "bn_leg": ex.get("bn_dir"),
            })
        out_sleeves.append({
            "id": sid,
            "label": sl.get("label", sid),
            "style": sl.get("style", "trend"),
            "realized_pnl": round(real, 4),
            "upnl": round(upnl, 4),
            "open_count": len(op),
            "pending_count": pend_by_s.get(sid, 0),
            "closed_count": len(cl),
            "wins": wins,
            "best_spread_apr": round(float(storage.kv_get(conn, f"hl_sh_best_apr_{sid}", "0") or 0) * 100.0, 2) if sl.get("kind") == "funding_carry" else None,
            "min_apr_pct": round(float(sl.get("min_apr", 0.0)) * 100.0, 1) if sl.get("kind") == "funding_carry" else None,
            "positions": plist,
        })
        tot_real += real
        tot_upnl += upnl
        tot_open += len(op)
        tot_pend += pend_by_s.get(sid, 0)
        tot_closed += len(cl)

    return {
        "updated_at": utc_iso(),
        "note": "Mainnet HL + Binance books · fees & exact funding · $0 real",
        "realized_pnl": round(tot_real, 4),
        "upnl_total": round(tot_upnl, 4),
        "open_count": tot_open,
        "pending_count": tot_pend,
        "closed_count": tot_closed,
        "sleeves": out_sleeves,
    }
