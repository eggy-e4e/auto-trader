import json
import os

from . import storage
from .automation import automation_state
from .config import DATA_DIR, load_config, stop_file_exists
from .live_pm import order_window_counts
from .util import utc_iso

STATUS_PATH = DATA_DIR / "pm_live_status.json"
OPEN_MARKS_KEY = "pm_live_open_marks_json"
DISMISSED_HISTORY_KEY = "pm_dismissed_history_json"


def dismissed_history_ids(conn):
    try:
        arr = json.loads(storage.kv_get(conn, DISMISSED_HISTORY_KEY, "[]") or "[]")
        return {str(x) for x in arr}
    except Exception:
        return set()


def dismiss_history(conn, order_ids=None, dismiss_all=False):
    rows = conn.execute("SELECT id, order_id FROM live_orders WHERE status NOT IN ('LIVE','FILLED')").fetchall()
    closed_keys = {str(r["order_id"] or r["id"]) for r in rows}
    cur = dismissed_history_ids(conn)
    if dismiss_all:
        cur |= closed_keys
    elif order_ids:
        cur |= {str(x) for x in order_ids if str(x) in closed_keys}
    saved = sorted(cur)[-2000:]
    storage.kv_set(conn, DISMISSED_HISTORY_KEY, json.dumps(saved))
    return len(saved)


def _compute_open_marks(token_ids, timeout=3.5):
    import urllib.request
    from .polymarket.client import CLOB

    ids = [str(t) for t in dict.fromkeys(token_ids) if t][:50]
    if not ids:
        return {}
    payload = json.dumps([{"token_id": t} for t in ids]).encode()
    req = urllib.request.Request(
        f"{CLOB}/books", data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "auto-trader/0.1"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rows = json.loads(resp.read().decode())
    except Exception:
        return {}
    marks = {}
    for b in rows:
        bids = [float(x["price"]) for x in b.get("bids", []) if x.get("price") is not None]
        asks = [float(x["price"]) for x in b.get("asks", []) if x.get("price") is not None]
        bb = max(bids) if bids else None
        ba = min(asks) if asks else None
        if bb is None and ba is None:
            continue
        spread = round(ba - bb, 4) if (bb is not None and ba is not None) else None
        marks[str(b.get("asset_id"))] = {"best_bid": bb, "best_ask": ba, "spread": spread}
    return marks


def _maybe_spawn_portfolio_refresh(conn):
    import subprocess
    import sys
    import time

    now = time.time()
    last_spawn = float(storage.kv_get(conn, "pm_live_port_spawn_ts", "0") or 0)
    if now - last_spawn < 30:
        return
    storage.kv_set(conn, "pm_live_port_spawn_ts", str(now))
    root = DATA_DIR.parent
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src")
    try:
        subprocess.Popen(
            [sys.executable, "-m", "autotrader", "pm-portfolio-refresh"],
            cwd=str(root), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


def _row_dict(r):
    return {k: r[k] for k in r.keys()}


def save_port_cache(port, conn=None):
    if not port or port.get("error") or port.get("equity") is None:
        return
    slim = {
        "equity": port.get("equity"),
        "cash_usd": port.get("cash_usd"),
        "positions_value": port.get("positions_value"),
        "open_exposure_total": port.get("open_exposure_total"),
        "active_positions": port.get("active_positions"),
        "live_open_orders": port.get("live_open_orders"),
        "order_budget": port.get("order_budget"),
        "attempt_budget": port.get("attempt_budget"),
        "updated_at": utc_iso(),
    }
    if conn is not None:
        storage.kv_set(conn, "pm_live_port_cache_json", json.dumps(slim))
    else:
        c = storage.connect()
        try:
            storage.kv_set(c, "pm_live_port_cache_json", json.dumps(slim))
        finally:
            c.close()


def _refresh_live_portfolio(conn, pm_cfg, maintain=True):
    import time

    last = float(storage.kv_get(conn, "pm_live_port_last_refresh_ts", "0") or 0)
    if time.time() - last < 6:
        return
    from .polymarket.live_client import get_session_client
    from .live_pm import _live_portfolio, maintain_live

    cfg = load_config()
    client = get_session_client()
    try:
        if maintain:
            maintain_live(conn, cfg, client)
        port, _, _ = _live_portfolio(conn, cfg["polymarket"], client, {})
        save_port_cache(port, conn)
        open_tids = [
            r[0] for r in conn.execute(
                "SELECT token_id FROM live_orders WHERE status IN ('LIVE','FILLED')"
            ).fetchall() if r[0]
        ]
        try:
            marks = _compute_open_marks(open_tids) if open_tids else {}
            storage.kv_set(conn, OPEN_MARKS_KEY, json.dumps(marks))
        except Exception:
            pass
        storage.kv_set(conn, "pm_live_port_last_refresh_ts", str(time.time()))
        storage.kv_set(conn, "pm_live_port_refresh_error", "")
    finally:
        client.close()


def build_status_snapshot(conn=None, refresh_live=True, fast=False):
    import time

    own = conn is None
    conn = conn or storage.connect()
    try:
        if fast:
            try:
                _maybe_spawn_portfolio_refresh(conn)
            except Exception:
                pass
        elif refresh_live:
            try:
                _refresh_live_portfolio(conn, load_config()["polymarket"], maintain=False)
            except Exception as e:
                storage.kv_set(conn, "pm_live_port_refresh_error", str(e)[:160])
        from .live_pm import filled_window_counts
        pm_cfg = load_config()["polymarket"]
        day_used, week_used = filled_window_counts(conn)
        att_day, att_week = order_window_counts(conn)
        day_cap = int(pm_cfg.get("live_max_orders_per_day", 10))
        week_cap = int(pm_cfg.get("live_max_orders_per_week", 40))

        open_rows = conn.execute(
            "SELECT question, outcome, league, price, shares, size_matched, sold_shares, sale_proceeds, stake, status, game_start, placed_at, token_id, model_prob "
            "FROM live_orders WHERE status IN ('LIVE','FILLED') ORDER BY placed_at DESC LIMIT 30"
        ).fetchall()
        recent_rows = conn.execute(
            "SELECT id, order_id, question, outcome, league, price, shares, size_matched, sold_shares, sale_proceeds, stake, status, pnl, clv, settled_at, placed_at, note "
            "FROM live_orders WHERE status NOT IN ('LIVE','FILLED') ORDER BY placed_at DESC LIMIT 200"
        ).fetchall()
        hidden_ids = dismissed_history_ids(conn)
        recent_rows = [r for r in recent_rows if str(r["order_id"] or r["id"]) not in hidden_ids][:20]
        agg = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(pnl),0), SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END), AVG(clv) "
            "FROM live_orders WHERE status='SETTLED'"
        ).fetchone()

        cache_raw = storage.kv_get(conn, "pm_live_port_cache_json", "")
        try:
            port_cache = json.loads(cache_raw) if cache_raw else {}
        except Exception:
            port_cache = {}

        session_addr = None
        from .envfile import load_env
        from .polymarket.owner_admin import address_from_private_key
        vals = load_env()
        sk = vals.get("PM_SESSION_PRIVATE_KEY", "")
        if sk:
            try:
                session_addr = address_from_private_key(sk)
            except Exception:
                session_addr = None

        try:
            open_marks = json.loads(storage.kv_get(conn, OPEN_MARKS_KEY, "{}") or "{}")
        except Exception:
            open_marks = {}
        if fast:
            open_tids = [r["token_id"] for r in open_rows if r["token_id"]]
            last_marks_ts = float(storage.kv_get(conn, "pm_live_marks_ts", "0") or 0)
            if open_tids and time.time() - last_marks_ts >= 4:
                storage.kv_set(conn, "pm_live_marks_ts", str(time.time()))
                fresh = _compute_open_marks(open_tids)
                if fresh:
                    open_marks.update(fresh)
                    storage.kv_set(conn, OPEN_MARKS_KEY, json.dumps(open_marks))
        else:
            missing_tids = [r["token_id"] for r in open_rows if r["token_id"] and r["token_id"] not in open_marks]
            if missing_tids and refresh_live:
                try:
                    extra = _compute_open_marks(missing_tids, timeout=6.0)
                    open_marks.update(extra)
                    storage.kv_set(conn, OPEN_MARKS_KEY, json.dumps(open_marks))
                except Exception:
                    pass

        open_bets = []
        for r in open_rows:
            d = _row_dict(r)
            mk = open_marks.get(str(d.get("token_id"))) or {}
            d["best_bid"] = mk.get("best_bid")
            d["best_ask"] = mk.get("best_ask")
            d["spread"] = mk.get("spread")
            open_bets.append(d)

        halted = storage.is_halted(conn, "pm")
        payload = {
            "updated_at": utc_iso(),
            "wallet": (vals.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip(),
            "session_address": session_addr,
            "stopped": stop_file_exists(),
            "halted": halted,
            "halt_reason": storage.kv_get(conn, "pm_halt_reason", "") if halted else "",
            "automation": automation_state(),
            "port": port_cache,
            "order_budget": {
                "day_used": day_used, "day_cap": day_cap,
                "week_used": week_used, "week_cap": week_cap,
            },
            "attempt_budget": {
                "day_used": att_day, "day_cap": int(pm_cfg.get("live_max_attempts_per_day", 40)),
                "week_used": att_week, "week_cap": int(pm_cfg.get("live_max_attempts_per_week", 120)),
            },
            "totals": {
                "settled_count": int(agg[0] or 0),
                "realized_pnl": round(float(agg[1] or 0.0), 4),
                "wins": int(agg[2] or 0),
                "avg_clv": round(float(agg[3]), 4) if agg[3] is not None else None,
            },
            "open_bets": open_bets,
            "recent_orders": [_row_dict(r) for r in recent_rows],
        }
        tmp = STATUS_PATH.with_name(f"pm_live_status.{os.getpid()}.json.tmp")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, STATUS_PATH)
        finally:
            if tmp.exists():
                tmp.unlink()
        return payload
    finally:
        if own:
            conn.close()
