import math
import statistics
import time
import urllib.request
import json
from datetime import datetime, timezone

from . import storage
from .risk.hyperliquid import evaluate_perp_order


def _post_hl(url, body):
    req = urllib.request.Request(
        url.rstrip("/") + "/info",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "auto-trader/0.1"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def _ema(vals, span):
    if not vals:
        return None
    alpha = 2.0 / (span + 1)
    e = vals[0]
    for v in vals[1:]:
        e = alpha * v + (1 - alpha) * e
    return e


def get_unified_usdc(api_url, address):
    st = _post_hl(api_url, {"type": "spotClearinghouseState", "user": address})
    for b in st.get("balances", []):
        if b.get("coin") == "USDC":
            return float(b.get("total") or 0)
    return 0.0


def hl_state(conn, cfg, mids):
    hl = cfg["hyperliquid"]
    open_rows = conn.execute("SELECT * FROM hl_trades WHERE status='OPEN'").fetchall()
    realized_all = conn.execute("SELECT COALESCE(SUM(pnl),0) FROM hl_trades WHERE status='CLOSED'").fetchone()[0]
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    realized_day = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) FROM hl_trades WHERE status='CLOSED' AND closed_at LIKE ?",
        (day + "%",),
    ).fetchone()[0]
    upnl = 0.0
    for r in open_rows:
        m = mids.get(r["coin"], r["entry_price"])
        upnl += r["size"] * (m - r["entry_price"]) if r["side"] == "BUY" else r["size"] * (r["entry_price"] - m)
    eq = hl["paper_capital_usd"] + realized_all + upnl
    peak = max(float(storage.kv_get(conn, "hl_peak_equity", hl["paper_capital_usd"])), eq)
    storage.kv_set(conn, "hl_peak_equity", peak)
    return {
        "equity": eq, "peak_equity": peak, "realized_all": realized_all, "realized_day": realized_day,
        "upnl": upnl, "open_positions": len(open_rows), "daily_realized_pnl": realized_day,
    }


def hl_paper_tick(conn, cfg):
    hl = cfg["hyperliquid"]
    api_url = hl["api_url"]
    mids = {k: float(v) for k, v in _post_hl(api_url, {"type": "allMids"}).items()}
    now_ts = int(time.time())
    for coin in hl["watch_coins"]:
        if coin in mids:
            conn.execute("INSERT INTO hl_ticks(ts, coin, mid) VALUES(?,?,?)", (now_ts, coin, mids[coin]))
    conn.commit()

    books = {}
    for coin in hl["watch_coins"]:
        bk = _post_hl(api_url, {"type": "l2Book", "coin": coin})
        levels = bk.get("levels", [[], []])
        bb = float(levels[0][0]["px"]) if levels[0] else mids.get(coin, 0)
        ba = float(levels[1][0]["px"]) if len(levels) > 1 and levels[1] else bb
        books[coin] = (bb, ba)

    open_rows = conn.execute("SELECT * FROM hl_trades WHERE status='OPEN'").fetchall()
    taker_fee_rate = hl["taker_fee_bps"] / 10_000.0
    maker_fee_rate = hl["maker_fee_bps"] / 10_000.0

    for r in open_rows:
        bb, ba = books.get(r["coin"], (r["entry_price"], r["entry_price"]))
        exit_p = None
        reason = None
        fee_rate = maker_fee_rate
        if r["side"] == "BUY":
            if bb <= r["sl_price"]:
                exit_p, reason, fee_rate = bb, "stop_loss", taker_fee_rate
            elif bb >= r["tp_price"]:
                exit_p, reason = r["tp_price"], "take_profit"
        else:
            if ba >= r["sl_price"]:
                exit_p, reason, fee_rate = ba, "stop_loss", taker_fee_rate
            elif ba <= r["tp_price"]:
                exit_p, reason = r["tp_price"], "take_profit"
        if exit_p is not None:
            pnl_price = (exit_p - r["entry_price"]) * r["size"] if r["side"] == "BUY" else (r["entry_price"] - exit_p) * r["size"]
            exit_fee = exit_p * r["size"] * fee_rate
            total_fee = (r["fee_usd"] or 0) + exit_fee
            pnl = round(pnl_price - total_fee, 4)
            conn.execute(
                "UPDATE hl_trades SET status='CLOSED', closed_at=?, exit_price=?, fee_usd=?, pnl=?, close_reason=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), exit_p, total_fee, pnl, reason, r["id"]),
            )
            conn.commit()
            storage.log_signal(conn, "hl", r["id"], "HL_CLOSE", f"{reason}: pnl ${pnl:+.3f}", r["coin"])

    from .config import stop_file_exists
    if stop_file_exists():
        return None

    state = hl_state(conn, cfg, mids)
    if (state["peak_equity"] - state["equity"]) >= hl["max_drawdown_usd"] and not storage.is_halted(conn, "hl"):
        storage.set_halted(conn, "hl", f"HL max drawdown breached (equity {state['equity']:.2f})")
        return None
    if state["daily_realized_pnl"] <= -hl["daily_loss_limit_usd"]:
        storage.log_signal(conn, "hl", None, "SKIP", "daily loss limit reached", state["daily_realized_pnl"])
        return None
    if state["open_positions"] >= hl["max_open_positions"]:
        return None

    for coin in hl["watch_coins"]:
        ticks = [row["mid"] for row in conn.execute(
            "SELECT mid FROM hl_ticks WHERE coin=? ORDER BY ts DESC LIMIT 120", (coin,)
        ).fetchall()][::-1]
        n_slow = hl["ema_slow"]
        if len(ticks) < n_slow + 3:
            continue
        ef_now, es_now = _ema(ticks, hl["ema_fast"]), _ema(ticks, n_slow)
        crossed_up = any(_ema(ticks[:k], hl["ema_fast"]) > _ema(ticks[:k], n_slow) and _ema(ticks[:k - 1], hl["ema_fast"]) <= _ema(ticks[:k - 1], n_slow) for k in range(len(ticks) - 3, len(ticks)))
        crossed_dn = any(_ema(ticks[:k], hl["ema_fast"]) < _ema(ticks[:k], n_slow) and _ema(ticks[:k - 1], hl["ema_fast"]) >= _ema(ticks[:k - 1], n_slow) for k in range(len(ticks) - 3, len(ticks)))
        if not crossed_up and not crossed_dn:
            continue

        bb, ba = books[coin]
        entry = ba if crossed_up else bb
        side = "BUY" if crossed_up else "SELL"
        rets = [math.log(ticks[i] / ticks[i - 1]) for i in range(max(1, len(ticks) - 20), len(ticks))]
        sigma_bps = (statistics.pstdev(rets) if len(rets) > 1 else 0.0) * 10_000
        stop_frac = max(hl["min_stop_bps"] / 10_000.0, min(150 / 10_000.0, 2.0 * sigma_bps / 10_000.0))
        sl = entry * (1 - stop_frac) if side == "BUY" else entry * (1 + stop_frac)
        tp_dist = stop_frac * hl["tp_rr_multiple"]
        tp = entry * (1 + tp_dist) if side == "BUY" else entry * (1 - tp_dist)

        risk_usd = hl["risk_per_trade_usd"]
        size = max(risk_usd / (entry * stop_frac), hl["min_order_notional_usd"] * 1.05 / entry)
        size = math.floor(size * 10000) / 10000
        order = {"side": side, "price": entry, "size": size, "sl_price": sl, "leverage": hl["leverage"], "margin_mode": "isolated"}
        halted = storage.is_halted(conn, "hl")
        d = evaluate_perp_order(order, state, hl, halted=halted)
        storage.log_signal(conn, "hl", coin, "HL_SIGNAL", f"{side} -> {d.reason}", f"entry={entry} sl={sl:.2f} tp={tp:.2f} size={size}")
        if not d.ok:
            continue
        margin = entry * size / hl["leverage"]
        entry_fee = entry * size * taker_fee_rate
        conn.execute(
            """INSERT INTO hl_trades
               (coin, side, opened_at, entry_price, size, leverage, margin, sl_price, tp_price, status, fee_usd)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (coin, side, datetime.now(timezone.utc).isoformat(), entry, size, hl["leverage"], margin, sl, tp, "OPEN", entry_fee),
        )
        conn.commit()
        return {"coin": coin, "side": side, "entry": entry, "size": size, "sl": sl, "tp": tp}
    return None
