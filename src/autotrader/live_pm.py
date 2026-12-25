import json
import math
import time

from . import storage
from .config import DATA_DIR, stop_file_exists
from .paper_pm import build_pm_candidates
from .pm_external import build_external_fair_candidates
from .polymarket.client import get_books, get_market_by_id
from .polymarket.live_client import (
    cancel_all_own_orders,
    cancel_orders_safe,
    compute_gtd_expiration,
    fetch_approvals_ok,
    fetch_cash_usd,
    fetch_session_open_orders,
    fetch_wallet_open_orders,
    get_order_safe,
    get_session_client,
    place_post_only_buy,
    place_post_only_sell,
)
from .risk.polymarket import evaluate_bet
from .util import get_json, parse_iso, utc_iso, utc_now


def _g(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def order_window_counts(conn, now_dt=None):
    from datetime import datetime, timedelta, timezone

    from .util import parse_iso

    now_dt = now_dt or datetime.now(timezone.utc)
    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=day_start.weekday())
    day_used = 0
    week_used = 0
    for (placed_at,) in conn.execute("SELECT placed_at FROM live_orders").fetchall():
        dt = parse_iso(placed_at)
        if dt is None:
            continue
        if dt >= week_start:
            week_used += 1
            if dt >= day_start:
                day_used += 1
    return day_used, week_used


def filled_window_counts(conn, now_dt=None):
    from datetime import datetime, timedelta, timezone

    now_dt = now_dt or datetime.now(timezone.utc)
    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=day_start.weekday())
    day_used = 0
    week_used = 0
    for placed_at, sm in conn.execute("SELECT placed_at, COALESCE(size_matched, 0) FROM live_orders").fetchall():
        if float(sm or 0) <= 1e-9:
            continue
        dt = parse_iso(placed_at)
        if dt is None:
            continue
        if dt >= week_start:
            week_used += 1
            if dt >= day_start:
                day_used += 1
    return day_used, week_used


def requote_live_orders(conn, pm_cfg, client, place=False):
    """Cancel resting bids that have been outbid by >=1 tick (cooldown-bounded) so the scan can re-post fresh bids."""
    if not place or stop_file_exists() or storage.is_halted(conn, "pm"):
        return 0
    rows = conn.execute("SELECT * FROM live_orders WHERE status='LIVE'").fetchall()
    rows = [r for r in rows if float(r["size_matched"] or 0) < float(r["shares"] or 0) - 1e-9]
    if not rows:
        return 0
    now_ts = time.time()
    cd_min = float(pm_cfg.get("requote_cooldown_minutes", 10))
    max_per_tick = int(pm_cfg.get("requote_max_per_tick", 4))
    try:
        cd = json.loads(storage.kv_get(conn, "pm_live_requote_cd_json", "{}") or "{}")
    except Exception:
        cd = {}
    books = get_books([r["token_id"] for r in rows])
    now_dt = utc_now()
    requoted = 0
    for r in rows:
        if requoted >= max_per_tick:
            break
        tid = str(r["token_id"])
        if now_ts - float(cd.get(tid, 0) or 0) < cd_min * 60:
            continue
        gdt = parse_iso(r["game_start"])
        if gdt and (gdt - now_dt).total_seconds() / 60.0 <= pm_cfg["cancel_unfilled_minutes_before_start"]:
            continue
        b = books.get(tid, {})
        bb = b.get("best_bid")
        tick = float(b.get("tick") or 0.01)
        if bb is None or float(bb) < float(r["price"]) + tick - 1e-9:
            continue
        cancel_orders_safe(client, [r["order_id"]])
        row_ord = get_order_safe(client, r["order_id"])
        raw_st = str(_g(row_ord, "status", "") or "").upper()
        if row_ord is not None and raw_st not in ("CANCELED", "CANCELLED", "EXPIRED", "MATCHED"):
            continue
        sm = float(_g(row_ord, "size_matched", r["size_matched"]) or 0)
        st = "FILLED" if sm > 1e-9 else "CANCELED"
        conn.execute(
            "UPDATE live_orders SET status=?, size_matched=?, last_sync_at=?, note=? WHERE id=?",
            (st, sm, utc_iso(), "REQUOTE_OUTBID" if st == "CANCELED" else "REQUOTE_PARTIAL_FILL", r["id"]),
        )
        cd[tid] = now_ts
        requoted += 1
        storage.log_signal(conn, "pm", r["id"], "LIVE_REQUOTE", f"canceled outbid bid px={r['price']} (new bb={bb}) for re-quote", r["question"])
    if requoted:
        conn.commit()
        storage.kv_set(conn, "pm_live_requote_cd_json", json.dumps(cd))
    return requoted


def cancel_low_edge_bids(conn, pm_cfg, client, candidates, place=False):
    """Cancel unfilled resting bids whose current blended edge at our bid price fell below min_edge (or signal blocked).

    Never touches partially/fully filled orders; skips tokens missing from fresh candidates so stale/missing books never cancel blind.
    """
    if not place or stop_file_exists() or storage.is_halted(conn, "pm"):
        return 0
    if not pm_cfg.get("edge_cancel_unfilled_enabled", True):
        return 0
    cand_by_token = {str(c["token_id"]): c for c in candidates or [] if c.get("token_id")}
    rows = conn.execute(
        "SELECT id, order_id, token_id, question, price, shares, size_matched FROM live_orders "
        "WHERE status='LIVE' ORDER BY placed_at ASC"
    ).fetchall()
    max_per_tick = int(pm_cfg.get("edge_cancel_max_per_tick", 6))
    canceled = 0
    for r in rows:
        if canceled >= max_per_tick:
            break
        if float(r["size_matched"] or 0.0) > 1e-9:
            continue
        c = cand_by_token.get(str(r["token_id"]))
        if c is None:
            continue
        edge_at_bid = float(c.get("model_prob") or 0.0) - float(r["price"])
        min_edge = float(c.get("min_edge", pm_cfg.get("min_model_edge", 0.04)))
        cancel_min_edge = float(c.get("cancel_min_edge", min_edge))
        blocked = bool(c.get("signal_block"))
        if not blocked and edge_at_bid >= cancel_min_edge - 1e-9:
            continue
        try:
            cancel_orders_safe(client, [r["order_id"]])
            od = get_order_safe(client, r["order_id"])
            st_up = str(_g(od, "status", "") or "").upper() if od is not None else ""
            if od is not None and st_up not in ("CANCELED", "CANCELLED", "EXPIRED", "MATCHED"):
                continue
            sm = float(_g(od, "size_matched", r["size_matched"] or 0.0) or 0.0) if od is not None else float(r["size_matched"] or 0.0)
            st = "FILLED" if sm > 1e-9 else "CANCELED"
            note = "EDGE_LOSS" if st == "CANCELED" else "EDGE_LOSS_PARTIAL"
            conn.execute(
                "UPDATE live_orders SET status=?, size_matched=?, last_sync_at=?, note=? WHERE id=?",
                (st, sm, utc_iso(), note, r["id"]),
            )
            canceled += 1
            reason = c.get("signal_block") or f"edge {edge_at_bid:+.3f} < cancel {cancel_min_edge:.3f} at bid {float(r['price']):.3f}"
            storage.log_signal(conn, "pm", r["id"], "LIVE_EDGE_CANCEL", reason, r["question"])
        except Exception as e:
            storage.log_signal(conn, "pm", r["id"], "LIVE_EDGE_CANCEL_ERR", str(e)[:140], r["question"])
    if canceled:
        conn.commit()
    return canceled


def _is_sell_order(o):
    return str(_g(o, "side", "BUY") or "BUY").upper() == "SELL"


def reserved_open_order_usd(wallet_open_orders):
    total = 0.0
    for o in wallet_open_orders or []:
        if _is_sell_order(o):
            continue
        rem = max(0.0, float(_g(o, "original_size", 0) or 0) - float(_g(o, "size_matched", 0) or 0))
        total += rem * float(_g(o, "price", 0) or 0)
    return round(total, 6)


def build_live_portfolio(cash_usd, positions, wallet_open_orders, cond_to_match, daily_realized_pnl=0.0, peak_prev=None):
    def match_for(o):
        cid = _g(o, "condition_id") or ""
        return cond_to_match.get(cid, cid)

    pos_by_match = {}
    positions_value = 0.0
    active_pos_count = 0
    for p in positions or []:
        size = float(_g(p, "current_size", 0) or 0)
        if size <= 1e-9:
            continue
        positions_value += float(_g(p, "current_value", 0) or 0)
        redeemable = bool(_g(p, "redeemable", False)) or _g(p, "status") in ("REDEEMABLE", "CLOSED")
        if redeemable:
            continue
        active_pos_count += 1
        cost = _g(p, "total_cost_usdc")
        if cost is None:
            cost = _g(p, "entry_cost_usdc")
        if cost is None:
            cost = size * float(_g(p, "avg_price", 0) or 0)
        mk = match_for(p)
        pos_by_match[mk] = pos_by_match.get(mk, 0.0) + float(cost)

    order_by_match = {}
    live_order_cnt = 0
    for o in wallet_open_orders or []:
        if _is_sell_order(o):
            continue
        rem = max(0.0, float(_g(o, "original_size", 0) or 0) - float(_g(o, "size_matched", 0) or 0))
        if rem <= 1e-9:
            continue
        live_order_cnt += 1
        cost = rem * float(_g(o, "price", 0) or 0)
        mk = match_for(o)
        order_by_match[mk] = order_by_match.get(mk, 0.0) + cost

    match_exposure = dict(pos_by_match)
    for mk, v in order_by_match.items():
        match_exposure[mk] = match_exposure.get(mk, 0.0) + v

    equity = round(cash_usd + positions_value, 4)
    peak = max(float(peak_prev) if peak_prev is not None else equity, equity)
    return {
        "cash_usd": round(cash_usd, 4),
        "positions_value": round(positions_value, 4),
        "open_exposure_total": round(sum(pos_by_match.values()) + sum(order_by_match.values()), 4),
        "match_exposure": match_exposure,
        "open_count": active_pos_count + live_order_cnt,
        "active_positions": active_pos_count,
        "live_open_orders": live_order_cnt,
        "daily_realized_pnl": daily_realized_pnl,
        "equity": equity,
        "peak_equity": peak,
    }


def _fetch_wallet_positions(wallet):
    raw = get_json("https://data-api.polymarket.com/v2/positions", {"user": wallet, "limit": 500})
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        return raw.get("data") or raw.get("positions") or []
    return []


def _resolve_condition_matches(cond_ids, cache):
    unknown = [c for c in dict.fromkeys(cond_ids) if c and c not in cache]
    for cid in unknown[:20]:
        try:
            rows = get_json("https://gamma-api.polymarket.com/markets", {"condition_ids": cid}, timeout=15)
            m = rows[0] if isinstance(rows, list) and rows else (rows if isinstance(rows, dict) else None)
            if m:
                evs = m.get("events") or []
                ev_id = str(evs[0].get("id")) if evs and evs[0].get("id") else (m.get("eventId") or cid)
                neg = m.get("negRiskMarketID") or ""
                cache[cid] = str(neg) if neg else str(ev_id)
            else:
                cache[cid] = cid
        except Exception:
            cache[cid] = cid


def recompute_sale_aggregates(conn):
    """Idempotently derive sold_shares / sale_proceeds on live_orders from live_sales rows."""
    conn.execute(
        """UPDATE live_orders SET
            sold_shares = (SELECT COALESCE(SUM(size_matched),0) FROM live_sales WHERE buy_row_id=live_orders.id),
            sale_proceeds = (SELECT COALESCE(SUM(size_matched*price),0) FROM live_sales WHERE buy_row_id=live_orders.id)
        WHERE id IN (SELECT DISTINCT buy_row_id FROM live_sales)"""
    )


def manage_live_sales(conn, pm_cfg, client, sess_open=None):
    """Sync SELL order fills from CLOB, roll up sold_shares/sale_proceeds, and close out fully-sold positions.

    Fully-sold positions transition to status='SETTLED' (note='SOLD_EXIT') with realized PnL booked now,
    freeing position slots and moving realized sale PnL into totals/daily_realized immediately.
    """
    sess_open = sess_open if sess_open is not None else {}
    rows = conn.execute("SELECT * FROM live_sales WHERE status='LIVE'").fetchall()
    now_iso = utc_iso()
    for s in rows:
        oid = s["order_id"]
        ord_api = sess_open.get(oid)
        if ord_api is None:
            ord_api = get_order_safe(client, oid)
        raw_st = str(_g(ord_api, "status", "") or "").upper() if ord_api is not None else ""
        shares = float(s["shares"] or 0.0)
        price = float(s["price"] or 0.0)
        sm = float(_g(ord_api, "size_matched", s["size_matched"] or 0.0) or 0.0) if ord_api is not None else float(s["size_matched"] or 0.0)
        closed = ord_api is None or raw_st in ("CANCELED", "CANCELLED", "EXPIRED", "MATCHED")
        if closed or sm >= shares - 1e-9:
            st = "FILLED" if sm >= shares - 1e-9 else "CANCELED"
            conn.execute(
                "UPDATE live_sales SET status=?, size_matched=?, proceeds=?, last_sync_at=?, note=? WHERE id=?",
                (st, sm, round(sm * price, 6), now_iso, raw_st or "not_on_book", s["id"]),
            )
        else:
            conn.execute(
                "UPDATE live_sales SET size_matched=?, proceeds=?, last_sync_at=? WHERE id=?",
                (sm, round(sm * price, 6), now_iso, s["id"]),
            )
    recompute_sale_aggregates(conn)

    exited = 0
    filled_buys = conn.execute("SELECT * FROM live_orders WHERE status='FILLED' AND size_matched > 0").fetchall()
    for b in filled_buys:
        total_bought = float(b["size_matched"] or 0.0)
        sold_sh = float(b["sold_shares"] or 0.0)
        proceeds = float(b["sale_proceeds"] or 0.0)
        if sold_sh >= total_bought - 1e-9:
            open_rem = conn.execute(
                "SELECT order_id, (shares - COALESCE(size_matched,0)) FROM live_sales WHERE buy_row_id=? AND status='LIVE'",
                (b["id"],),
            ).fetchall()
            if open_rem:
                cancel_orders_safe(client, [r[0] for r in open_rem])
            avg_px = proceeds / sold_sh if sold_sh > 0 else float(b["price"])
            pnl = round(proceeds - total_bought * float(b["price"]), 4)
            conn.execute(
                "UPDATE live_orders SET status='SETTLED', settle_price=?, pnl=?, settled_at=?, note='SOLD_EXIT' WHERE id=?",
                (round(avg_px, 4), pnl, now_iso, b["id"]),
            )
            exited += 1
            storage.log_signal(conn, "pm", b["id"], "LIVE_SELL_EXIT", f"sold {sold_sh:g} sh for ${proceeds:.3f} (avg {avg_px:.3f}), realized ${pnl:+.3f}", b["question"])
    conn.commit()
    return exited


def cancel_stale_exit_sells(conn, pm_cfg, client, place=True):
    """Cancel resting SELL asks when spread blows out, ask is undercut, or EV vs fresh estimate is gone."""
    if not place or stop_file_exists() or storage.is_halted(conn, "pm"):
        return 0
    rows = conn.execute("SELECT * FROM live_sales WHERE status='LIVE'").fetchall()
    if not rows:
        return 0
    try:
        books = get_books([r["token_id"] for r in rows])
    except Exception:
        return 0  # fail-safe: never cancel SELLs on book-fetch failure
    now_ts = time.time()
    cd_min = float(pm_cfg.get("sell_cooldown_minutes", 15))
    max_exit_spread = float(pm_cfg.get("max_exit_spread", 0.03))
    max_per_tick = int(pm_cfg.get("sell_max_cancel_per_tick", 4))
    try:
        cd = json.loads(storage.kv_get(conn, "pm_live_sell_cd_json", "{}") or "{}")
    except Exception:
        cd = {}
    canceled = 0
    for r in rows:
        if canceled >= max_per_tick:
            break
        tid = str(r["token_id"])
        if now_ts - float(cd.get(tid, 0) or 0) < cd_min * 60:
            continue
        b = books.get(tid) or {}
        bb, ba = b.get("best_bid"), b.get("best_ask")
        if bb is None or ba is None:
            continue
        bb, ba = float(bb), float(ba)
        tick = float(b.get("tick") or 0.01)
        px = float(r["price"])
        spread = round(ba - bb, 4)
        reason = None
        if spread > max_exit_spread + 1e-9:
            reason = f"spread widened to {spread:.3f} > {max_exit_spread:.3f}"
        elif ba <= px - tick + 1e-9:
            reason = f"ask undercut: best_ask {ba:.3f} < our ask {px:.3f}"
        if reason is None:
            continue
        cancel_orders_safe(client, [r["order_id"]])
        row_ord = get_order_safe(client, r["order_id"])
        raw_st = str(_g(row_ord, "status", "") or "").upper() if row_ord is not None else ""
        if row_ord is not None and raw_st not in ("CANCELED", "CANCELLED", "EXPIRED", "MATCHED"):
            continue
        sm = float(_g(row_ord, "size_matched", r["size_matched"] or 0.0) or 0.0) if row_ord is not None else float(r["size_matched"] or 0.0)
        st = "FILLED" if sm >= float(r["shares"] or 0.0) - 1e-9 else "CANCELED"
        conn.execute(
            "UPDATE live_sales SET status=?, size_matched=?, proceeds=?, last_sync_at=?, note=? WHERE id=?",
            (st, sm, round(sm * px, 6), utc_iso(), "SELL_STALE", r["id"]),
        )
        cd[tid] = now_ts
        canceled += 1
        storage.log_signal(conn, "pm", r["buy_row_id"], "LIVE_SELL_CANCEL", f"canceled sell @ {px:.3f}: {reason}", r["question"])
    if canceled:
        recompute_sale_aggregates(conn)
        conn.commit()
        storage.kv_set(conn, "pm_live_sell_cd_json", json.dumps(cd))
    return canceled


def place_exit_sells(conn, pm_cfg, client, candidates, place=False, now_ts=None):
    """Place conservative maker-only (post-only) SELL exits when sell_price - q_est >= min_exit_edge.

    Conservative rules:
    - only fully-closed BUY positions (status='FILLED'), only pre-kickoff (>= sell_minutes_to_start_min before start, never in-play)
    - spread <= max_exit_spread, best_bid >= min_exit_price, available shares >= min_sell_shares
    - at most ONE open SELL per position; size never exceeds (size_matched - sold_shares - open_sell_remainder)
    - maker price joins best_ask, or improves best_ask by 1 tick only when still strictly above best_bid
    - entry band / signal_block are ignored on purpose (a token above entry band is a valid take-profit target)
    """
    if not place or stop_file_exists() or storage.is_halted(conn, "pm"):
        return 0
    if not pm_cfg.get("live_sell_take_profit_enabled", False):
        return 0
    cand_by_token = {str(c["token_id"]): c for c in candidates or [] if c.get("token_id") is not None}
    buys = conn.execute("SELECT * FROM live_orders WHERE status='FILLED' AND size_matched > 0 ORDER BY placed_at ASC").fetchall()
    if not buys:
        return 0

    now_ts = now_ts or time.time()
    now_dt = utc_now()
    min_exit_spread = float(pm_cfg.get("max_exit_spread", 0.03))
    min_exit_price = float(pm_cfg.get("min_exit_price", 0.05))
    min_exit_edge = float(pm_cfg.get("min_exit_edge", 0.05))
    min_sell_shares = float(pm_cfg.get("min_sell_shares", 5))
    cutoff_min = float(pm_cfg.get("sell_minutes_to_start_min", 10))
    ttl_min = pm_cfg.get("live_sell_ttl_minutes", 30)
    max_day = int(pm_cfg.get("live_max_sells_per_day", 20))
    cd_min = float(pm_cfg.get("sell_cooldown_minutes", 15))
    is_external = pm_cfg.get("live_strategy") == "external_sharp_fair"
    tp_pct = float(pm_cfg.get("external_tp_pct", 0.30))
    tp_min_profit = float(pm_cfg.get("external_tp_min_profit_per_share", 0.03))

    day_prefix = now_dt.strftime("%Y-%m-%d")
    day_used = int(conn.execute("SELECT COUNT(*) FROM live_sales WHERE placed_at LIKE ?", (day_prefix + "%",)).fetchone()[0])
    try:
        cd = json.loads(storage.kv_get(conn, "pm_live_sell_cd_json", "{}") or "{}")
    except Exception:
        cd = {}

    open_rem = {}
    for row in conn.execute("SELECT buy_row_id, (shares - COALESCE(size_matched,0)) AS rem FROM live_sales WHERE status='LIVE'").fetchall():
        open_rem[row[0]] = open_rem.get(row[0], 0.0) + max(0.0, float(row[1] or 0.0))

    tids_needed = []
    for b in buys:
        if open_rem.get(b["id"], 0.0) <= 1e-9:
            tids_needed.append(str(b["token_id"]))
    try:
        books = get_books(list(dict.fromkeys(tids_needed))) if tids_needed else {}
    except Exception:
        return 0

    placed = 0
    for b in buys:
        if day_used >= max_day:
            break
        if open_rem.get(b["id"], 0.0) > 1e-9:
            continue  # already an open SELL on this position
        tid = str(b["token_id"])
        if now_ts - float(cd.get(tid, 0) or 0) < cd_min * 60:
            continue
        sold_sh = float(b["sold_shares"] or 0.0)
        avail = float(b["size_matched"] or 0.0) - sold_sh
        sh_to_sell = int(math.floor(avail + 1e-9))
        if sh_to_sell < min_sell_shares:
            continue

        gm_ts = parse_iso(b["game_start"])
        if gm_ts is None or (gm_ts - now_dt).total_seconds() / 60.0 <= cutoff_min:
            continue  # require known future kickoff outside cutoff (no in-play SELLs)

        c = cand_by_token.get(tid)
        if c is None or c.get("model_prob") is None:
            continue  # no fresh model/fair estimate -> never sell blind
        q_est = float(c["model_prob"])

        bk = books.get(tid) or {}
        bb, ba = bk.get("best_bid"), bk.get("best_ask")
        if bb is None or ba is None:
            continue
        bb, ba = float(bb), float(ba)
        if bb < min_exit_price or (ba - bb) > min_exit_spread + 1e-9:
            continue
        tick = float(bk.get("tick") or c.get("tick") or 0.01)
        sell_price = round(ba - tick if (ba - tick) > bb + 1e-9 else ba, 4)
        sell_edge = round(sell_price - q_est, 4)
        ev_exit = sell_edge >= min_exit_edge - 1e-9
        tp_exit = False
        if is_external:
            entry_price = float(b["price"])
            tp_target = round(max(entry_price + tp_min_profit, min(q_est, entry_price * (1.0 + tp_pct))), 4)
            tp_exit = sell_price >= tp_target - 1e-9
        if not (ev_exit or tp_exit):
            continue

        exp_ts = compute_gtd_expiration(now_ts, ttl_min, b["game_start"], cutoff_minutes=cutoff_min)
        if exp_ts is None:
            continue

        res = place_post_only_sell(client, tid, sell_price, sh_to_sell, exp_ts)
        if not res.get("ok"):
            storage.log_signal(conn, "pm", b["id"], "LIVE_SELL_REJECT", f"{res.get('code')}: {res.get('reason')}", b["question"])
            continue
        conn.execute(
            """INSERT INTO live_sales
               (order_id, buy_row_id, placed_at, token_id, market_id, question, price, shares, size_matched, proceeds, status, expiration, game_start, last_sync_at, note)
               VALUES (?,?,?,?,?,?,?,?,0,0,'LIVE',?,?,?,?)""",
            (res["order_id"], b["id"], utc_iso(), tid, b["market_id"], b["question"], sell_price, sh_to_sell, exp_ts, b["game_start"], utc_iso(), "TP_MAKER"),
        )
        placed += 1
        day_used += 1
        storage.log_signal(conn, "pm", b["id"], "LIVE_SELL_PLACE", f"post-only SELL {sh_to_sell} @ {sell_price:.3f}, q_est={q_est:.3f}, edge={sell_edge:+.3f}, mode={'TP' if tp_exit else 'EV'}, bb/ba={bb:.2f}/{ba:.2f}", b["question"])
    if placed:
        conn.commit()
    return placed


def maintain_live(conn, cfg, client):
    import fcntl
    from pathlib import Path

    row = conn.execute("PRAGMA database_list").fetchone()
    db_file = row[2] if row and len(row) > 2 else None
    lock_path = Path(db_file).with_suffix(".maintain.lock") if db_file else DATA_DIR / "pm_maintain.lock"
    urgent = stop_file_exists() or storage.is_halted(conn, "pm")
    deadline = time.time() + (15.0 if urgent else 0.0)
    with open(lock_path, "w") as lf:
        acquired = False
        while True:
            try:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.time() >= deadline:
                    return
                time.sleep(0.25)
        try:
            return _maintain_live_impl(conn, cfg, client)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _maintain_live_impl(conn, cfg, client):
    pm_cfg = cfg["polymarket"]
    now = utc_now()
    halted = storage.is_halted(conn, "pm")

    sess_open = {}
    try:
        sess_open = {str(_g(o, "id")): o for o in fetch_session_open_orders(client)}
    except Exception:
        pass

    try:
        manage_live_sales(conn, pm_cfg, client, sess_open=sess_open)
        cancel_stale_exit_sells(conn, pm_cfg, client, place=True)
    except Exception as e:
        storage.log_signal(conn, "pm", None, "LIVE_SELL_SYNC_ERR", str(e)[:160], "")

    rows = conn.execute("SELECT * FROM live_orders WHERE status IN ('LIVE','FILLED')").fetchall()
    market_cache = {}

    def get_gm(mid):
        if mid not in market_cache:
            try:
                market_cache[mid] = get_market_by_id(mid)
            except Exception:
                market_cache[mid] = None
        return market_cache[mid]

    to_cancel_now = []
    for r in rows:
        ord_api = sess_open.get(r["order_id"])
        if ord_api is None and r["status"] == "LIVE":
            ord_api = get_order_safe(client, r["order_id"])

        gm_ts = parse_iso(r["game_start"])
        mins_to_start = (gm_ts - now).total_seconds() / 60.0 if gm_ts else None

        if r["status"] == "LIVE":
            if stop_file_exists() or halted:
                to_cancel_now.append(r)
                continue
            gm = None
            if mins_to_start is not None and mins_to_start <= pm_cfg["cancel_unfilled_minutes_before_start"]:
                to_cancel_now.append(r)
                continue
            if mins_to_start is not None and mins_to_start < 0:
                gm = get_gm(r["market_id"])
            if gm and (gm.get("closed") or not gm.get("acceptingOrders", True)):
                to_cancel_now.append(r)
                continue
            sm = float(_g(ord_api, "size_matched", 0) or 0) if ord_api is not None else r["size_matched"]
            if ord_api is None or str(_g(ord_api, "status", "")).upper() in ("CANCELED", "CANCELLED", "EXPIRED"):
                status = "FILLED" if sm > 1e-9 else "CANCELED"
                conn.execute(
                    "UPDATE live_orders SET status=?, size_matched=?, last_sync_at=?, note=? WHERE id=?",
                    (status, sm, utc_iso(), str(_g(ord_api, "status", "not_on_book")), r["id"]),
                )
            elif sm >= r["shares"] - 1e-9:
                conn.execute(
                    "UPDATE live_orders SET status='FILLED', size_matched=?, last_sync_at=? WHERE id=?",
                    (sm, utc_iso(), r["id"]),
                )
            else:
                conn.execute(
                    "UPDATE live_orders SET size_matched=?, last_sync_at=? WHERE id=?",
                    (sm, utc_iso(), r["id"]),
                )
        elif r["status"] == "FILLED":
            if mins_to_start is not None and mins_to_start <= 0 and r["close_prob"] is None:
                b = get_books([r["token_id"]]).get(str(r["token_id"]), {})
                bb, ba = b.get("best_bid"), b.get("best_ask")
                close_p = ((bb + ba) / 2) if (bb is not None and ba is not None) else r["price"]
                conn.execute(
                    "UPDATE live_orders SET close_prob=?, clv=? WHERE id=?",
                    (close_p, round(close_p - r["price"], 5), r["id"]),
                )
            if mins_to_start is not None and mins_to_start <= -60:
                gm = get_gm(r["market_id"])
                if gm and gm.get("closed"):
                    prices = gm.get("outcomePrices")
                    if isinstance(prices, str):
                        prices = json.loads(prices)
                    outcomes = gm.get("outcomes")
                    if isinstance(outcomes, str):
                        outcomes = json.loads(outcomes)
                    idx = next((i for i, o in enumerate(outcomes or []) if o.lower() == (r["outcome"] or "").lower()), 0)
                    sp = float(prices[idx])
                    shares_filled = float(r["size_matched"] or 0.0)
                    sold_sh = min(shares_filled, float(r["sold_shares"] or 0.0))
                    proceeds = float(r["sale_proceeds"] or 0.0)
                    remaining_sh = max(0.0, shares_filled - sold_sh)
                    pnl = round(proceeds + remaining_sh * sp - shares_filled * float(r["price"]), 4)
                    conn.execute(
                        "UPDATE live_orders SET status='SETTLED', settle_price=?, pnl=?, settled_at=? WHERE id=?",
                        (sp, pnl, utc_iso(), r["id"]),
                    )
                    storage.log_signal(
                        conn, "pm", r["id"], "LIVE_SETTLE",
                        f"pnl ${pnl:+.3f} (sold {sold_sh:g} sh -> ${proceeds:.3f} + {remaining_sh:g} sh held * {sp:.2f} - cost ${shares_filled*float(r['price']):.3f}; maker fee $0)",
                        r["question"],
                    )
    conn.commit()

    if to_cancel_now:
        ids = [r["order_id"] for r in to_cancel_now]
        cancel_orders_safe(client, ids)
        for r in to_cancel_now:
            row_ord = get_order_safe(client, r["order_id"])
            raw_st = str(_g(row_ord, "status", "") or "").upper()
            if row_ord is not None and raw_st not in ("CANCELED", "CANCELLED", "EXPIRED", "MATCHED") and str(_g(row_ord, "id")) in sess_open:
                continue
            sm = float(_g(row_ord, "size_matched", r["size_matched"]) or 0)
            st = "FILLED" if sm > 1e-9 else "CANCELED"
            conn.execute("UPDATE live_orders SET status=?, size_matched=?, last_sync_at=? WHERE id=?", (st, sm, utc_iso(), r["id"]))
        conn.commit()
        storage.log_signal(conn, "pm", None, "LIVE_CANCEL", f"requested cancel of {len(ids)} orders (cutoff/STOP/halt)", "")

    if (stop_file_exists() or halted) and sess_open:
        canceled_all = cancel_all_own_orders(client)
        try:
            manage_live_sales(conn, pm_cfg, client)
        except Exception:
            pass
        if canceled_all:
            storage.log_signal(conn, "pm", None, "LIVE_CANCEL_ALL", f"canceled {len(canceled_all)} session orders on STOP/halt", "")


def _error_port(conn, msg):
    cached = {}
    try:
        raw = storage.kv_get(conn, "pm_live_port_cache_json", "")
        cached = json.loads(raw) if raw else {}
    except Exception:
        cached = {}
    return {
        "error": msg,
        "equity": cached.get("equity"),
        "cash_usd": cached.get("cash_usd"),
        "open_exposure_total": cached.get("open_exposure_total"),
        "peak_equity": cached.get("peak_equity"),
        "match_exposure": {},
        "open_count": 999,
        "daily_realized_pnl": 0.0,
        "stale_port": True,
    }


def _live_portfolio(conn, pm_cfg, client, cond_to_match):
    cash_usd = fetch_cash_usd(client)
    positions = _fetch_wallet_positions(client.wallet)
    w_open = fetch_wallet_open_orders(client)
    day = utc_now().strftime("%Y-%m-%d")
    daily_realized = float(conn.execute(
        "SELECT COALESCE(SUM(pnl),0) FROM live_orders WHERE status='SETTLED' AND settled_at LIKE ?",
        (day + "%",),
    ).fetchone()[0])
    prev_peak_raw = storage.kv_get(conn, "pm_live_peak_equity", None)
    prev_peak = float(prev_peak_raw) if prev_peak_raw is not None else None
    port = build_live_portfolio(cash_usd, positions, w_open, cond_to_match, daily_realized, prev_peak)
    storage.kv_set(conn, "pm_live_peak_equity", port["peak_equity"])
    return port, w_open, positions


def preflight_info(client, pm_cfg):
    info = {"wallet": client.wallet, "wallet_type": client.wallet_type, "signer": getattr(client, "signer", None)}
    checks = []
    checks.append(("Deposit Wallet wallet_type", client.wallet_type == "DEPOSIT_WALLET", str(client.wallet_type)))
    try:
        cash = fetch_cash_usd(client)
        info["cash_usd"] = cash
        checks.append(("pUSD cash >= $5", cash >= 5.0, f"${cash:.2f}"))
    except Exception as e:
        info["cash_usd"] = None
        checks.append(("pUSD cash readable", False, f"error: {str(e)[:80]}"))
    try:
        ok = fetch_approvals_ok(client)
        info["approvals_ok"] = ok
        checks.append(("Trading approvals (all exchanges/adapters)", ok, "is_fully_approved" if ok else "MISSING — run `pm-owner approve`"))
    except Exception as e:
        info["approvals_ok"] = False
        checks.append(("Trading approvals readable", False, str(e)[:80]))
    try:
        w_open = fetch_wallet_open_orders(client)
        info["wallet_open_orders"] = len(w_open)
        checks.append(("Session can read wallet open orders", True, f"{len(w_open)} open"))
    except Exception as e:
        info["wallet_open_orders"] = None
        checks.append(("Session can read wallet open orders", False, str(e)[:80]))
    info["checks"] = checks
    info["all_green"] = all(c[1] for c in checks)
    return info


def _build_live_candidates(conn, cfg):
    pm_cfg = cfg["polymarket"]
    if pm_cfg.get("live_strategy") == "external_sharp_fair":
        cands, skip_notes, _ = build_external_fair_candidates(conn, pm_cfg)
        return cands, skip_notes
    return build_pm_candidates(conn, cfg)


def scan_live_pm(conn, cfg, client=None, place=False, confirm_live=False):
    pm_cfg = cfg["polymarket"]
    if place and confirm_live != "LIVE":
        raise ValueError("Refusing real-money order placement without confirm_live='LIVE' (CLI --confirm LIVE).")
    client = client or get_session_client()

    maintain_live(conn, cfg, client)
    halted = storage.is_halted(conn, "pm")

    cond_to_match = {}
    for r in conn.execute("SELECT condition_id, match_key FROM live_orders WHERE condition_id IS NOT NULL"):
        if r["condition_id"]:
            cond_to_match[r["condition_id"]] = r["match_key"]

    preflight = preflight_info(client, pm_cfg)
    place_allowed = preflight["all_green"] and not halted and not stop_file_exists()
    block_reason = None
    if not preflight["all_green"]:
        block_reason = "preflight checks not green"
    elif halted:
        block_reason = "sticky risk halt active"
    elif stop_file_exists():
        block_reason = "STOP file present"

    if preflight["approvals_ok"] and place_allowed:
        try:
            candidates, skip_notes = _build_live_candidates(conn, cfg)
            if place:
                cancel_low_edge_bids(conn, pm_cfg, client, candidates, place=True)
                requote_live_orders(conn, pm_cfg, client, place=True)
                if place_exit_sells(conn, pm_cfg, client, candidates, place=True):
                    manage_live_sales(conn, pm_cfg, client)
            _resolve_condition_matches([c["condition_id"] for c in candidates] + list(cond_to_match.keys()), cond_to_match)
            port, w_open, _ = _live_portfolio(conn, pm_cfg, client, cond_to_match)
        except Exception as e:
            return [], _error_port(conn, f"portfolio/candidate build failed (fail-closed): {str(e)[:140]}"), [], preflight
    else:
        candidates, _ = ([], [])
        if place or not place_allowed:
            try:
                candidates, _ = _build_live_candidates(conn, cfg)
            except Exception:
                pass
        port, w_open = {}, []
        try:
            port, w_open, _ = _live_portfolio(conn, pm_cfg, client, cond_to_match)
        except Exception as e:
            port = _error_port(conn, str(e)[:140])
        block_reason = block_reason or "approvals incomplete (run pm-owner approve)"

    results = []
    placed = []
    active_token_ids = {
        r["token_id"] for r in conn.execute("SELECT token_id FROM live_orders WHERE status IN ('LIVE','FILLED')").fetchall()
    }
    wallet_order_tokens = {str(_g(o, "asset_id")) for o in (w_open or []) if not _is_sell_order(o)}
    active_match_keys = {
        r["match_key"] for r in conn.execute(
            "SELECT DISTINCT match_key FROM live_orders WHERE status IN ('LIVE','FILLED') AND match_key IS NOT NULL"
        ).fetchall()
    }
    for o in (w_open or []):
        if not _is_sell_order(o):
            mk = cond_to_match.get(str(_g(o, "condition_id") or ""))
            if mk:
                active_match_keys.add(mk)
    free_cash = max(0.0, float(port.get("cash_usd") or 0.0) - reserved_open_order_usd(w_open))
    fill_day, fill_week = filled_window_counts(conn)
    att_day, att_week = order_window_counts(conn)
    day_cap = int(pm_cfg.get("live_max_orders_per_day", 10))
    week_cap = int(pm_cfg.get("live_max_orders_per_week", 40))
    att_day_cap = int(pm_cfg.get("live_max_attempts_per_day", 40))
    att_week_cap = int(pm_cfg.get("live_max_attempts_per_week", 120))
    port["order_budget"] = {"day_used": fill_day, "day_cap": day_cap, "week_used": fill_week, "week_cap": week_cap}
    port["attempt_budget"] = {"day_used": att_day, "day_cap": att_day_cap, "week_used": att_week, "week_cap": att_week_cap}
    ttl_min = pm_cfg.get("live_order_ttl_minutes", 720)
    now_ts = time.time()

    if port.get("peak_equity") is not None and port.get("equity") is not None and (port["peak_equity"] - port["equity"]) >= pm_cfg["max_drawdown_usd"] and not halted:
        storage.set_halted(conn, "pm", "Live PM max drawdown breached")
        halted = True

    for c in sorted(candidates, key=lambda x: -x.get("edge", 0)):
        if c.get("signal_block"):
            c["decision"] = c["signal_block"]
            results.append(c)
            continue
        min_edge = c.get("min_edge", pm_cfg["min_model_edge"])
        edge = c.get("edge", 0.0)
        if edge < min_edge:
            c["decision"] = f"edge {edge:+.3f} < min {min_edge:.3f}"
            results.append(c)
            continue
        if c["token_id"] in active_token_ids or c["token_id"] in wallet_order_tokens or conn.execute(
            "SELECT 1 FROM live_orders WHERE market_id=? AND status IN ('LIVE','FILLED') LIMIT 1", (c["market_id"],)
        ).fetchone():
            c["decision"] = "already holding/open on this market/token"
            results.append(c)
            continue
        if c.get("match_key") in active_match_keys:
            c["decision"] = "one-leg-per-match: another leg already open/filled on this match"
            results.append(c)
            continue
        d = evaluate_bet(c, port, pm_cfg, halted=halted)

        if not d.ok:
            c["decision"] = d.reason
            results.append(c)
            continue
        if not place_allowed:
            c["decision"] = f"WOULD PASS model/risk (live blocked: {block_reason})" if not place else f"BLOCKED: {block_reason}"
            results.append(c)
            continue
        if fill_day >= day_cap or fill_week >= week_cap:
            if fill_day >= day_cap:
                c["decision"] = f"daily filled-bet ceiling reached ({fill_day}/{day_cap} filled today)"
            else:
                c["decision"] = f"weekly filled-bet ceiling reached ({fill_week}/{week_cap} filled this week)"
            results.append(c)
            continue
        if att_day >= att_day_cap or att_week >= att_week_cap:
            if att_day >= att_day_cap:
                c["decision"] = f"daily order-attempt safety cap reached ({att_day}/{att_day_cap} submitted today)"
            else:
                c["decision"] = f"weekly order-attempt safety cap reached ({att_week}/{att_week_cap} submitted this week)"
            results.append(c)
            continue
        if c["stake"] > free_cash + 1e-9:
            c["decision"] = f"free cash ${free_cash:.2f} insufficient for ${c['stake']:.2f} stake (rest reserved in open bids)"
            results.append(c)
            continue
        if not place:
            c["decision"] = f"WOULD PLACE post-only GTD @ {c['limit_price']:.2f} (dry-run)"
            active_match_keys.add(c["match_key"])
            free_cash = round(free_cash - c["stake"], 6)
            fill_day += 1
            fill_week += 1
            att_day += 1
            att_week += 1
            port["order_budget"].update({"day_used": fill_day, "week_used": fill_week})
            port["attempt_budget"].update({"day_used": att_day, "week_used": att_week})
            results.append(c)
            continue

        exp_ts = compute_gtd_expiration(
            now_ts, ttl_min, c["game_start"], pm_cfg["cancel_unfilled_minutes_before_start"]
        )
        if exp_ts is None:
            c["decision"] = "remaining GTD window below CLOB min lifetime"
            results.append(c)
            continue
        res = place_post_only_buy(client, c, exp_ts)
        if not res["ok"]:
            c["decision"] = f"order rejected: {res['code']} {res['reason'][:60]}"
            results.append(c)
            storage.log_signal(conn, "pm", c["market_id"], "LIVE_REJECT", c["decision"], c["question"])
            continue
        init_sm = c["shares"] if str(res.get("status", "")).lower() == "matched" else 0.0
        st = "FILLED" if init_sm >= c["shares"] - 1e-9 else "LIVE"
        conn.execute(
            """INSERT INTO live_orders
               (order_id, placed_at, league, match_key, event_id, market_id, condition_id, token_id, question,
                outcome, price, shares, size_matched, stake, model_prob, expiration, status, game_start, rules_note)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (res["order_id"], utc_iso(), c["league"], c["match_key"], c.get("event_id", ""), c["market_id"],
             c["condition_id"], c["token_id"], c["question"], c["outcome"], c["limit_price"], c["shares"],
             init_sm, c["stake"], c["model_prob"], exp_ts, st, c["game_start"], c["rules_note"]),
        )
        conn.commit()
        active_token_ids.add(c["token_id"])
        active_match_keys.add(c["match_key"])
        free_cash = round(max(0.0, free_cash - c["stake"]), 6)
        att_day += 1
        att_week += 1
        if init_sm > 1e-9:
            fill_day += 1
            fill_week += 1
        port["order_budget"].update({"day_used": fill_day, "week_used": fill_week})
        port["attempt_budget"].update({"day_used": att_day, "week_used": att_week})
        port["open_exposure_total"] = round(port.get("open_exposure_total", 0) + c["stake"], 4)
        port["match_exposure"][c["match_key"]] = port["match_exposure"].get(c["match_key"], 0) + c["stake"]
        port["open_count"] = port.get("open_count", 0) + 1
        placed.append(c)
        c["decision"] = f"PLACED LIVE post-only GTD @ {c['limit_price']:.2f} (exp {exp_ts})"
        storage.log_signal(
            conn, "pm", c["market_id"], "PLACE_LIVE", c["decision"],
            f"px={c['price']} edge={edge} sharp={c.get('model_prob')} pm_mid={c.get('market_fair_prob')} cp={c.get('crowd_premium')}",
        )
        results.append(c)
    return results, port, placed, preflight
