import json
import os
import plistlib
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import storage
from .config import DATA_DIR, ROOT, load_config
from .live_hl_testnet import (
    AGENT_KEY_PATH,
    HALT_MODULE,
    STOP_FILE,
    TESTNET_URL,
    _cancel_all_orders,
    _exchange_positions,
    _max_leverages,
    ema_series,
    ensure_tables,
    format_price,
    format_size,
    get_testnet_clients,
)
from .util import utc_iso

HL_LABEL = "com.autotrader.hl-testnet"
HL_PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{HL_LABEL}.plist"


def _domain():
    return f"gui/{os.getuid()}"


def _run(args, timeout=20):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return 1, str(e)


def write_hl_plist():
    HL_PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    py = ROOT / ".venv" / "bin" / "python"
    payload = {
        "Label": HL_LABEL,
        "ProgramArguments": [
            str(py), "-m", "autotrader.live_hl_testnet",
        ],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PYTHONPATH": str(ROOT / "src")},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "StandardOutPath": str(DATA_DIR / "logs" / "hl-testnet.out.log"),
        "StandardErrorPath": str(DATA_DIR / "logs" / "hl-testnet.err.log"),
    }
    with HL_PLIST_PATH.open("wb") as f:
        plistlib.dump(payload, f)
    os.chmod(HL_PLIST_PATH, 0o644)
    return HL_PLIST_PATH


def hl_automation_state():
    target = f"{_domain()}/{HL_LABEL}"
    loaded = _run(["launchctl", "print", target], timeout=5)[0] == 0
    out = _run(["launchctl", "print", target], timeout=5)[1] if loaded else ""
    running = "state = running" in out
    pid = None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("pid = "):
            try:
                pid = int(s.split("=", 1)[1].strip())
            except ValueError:
                pass
    return {"installed": HL_PLIST_PATH.exists(), "loaded": loaded, "running": running, "pid": pid}


def _flatten_now():
    """Cancel open orders only AFTER positions are closed (keeps SL/TP live as backup until flat)."""
    aex, info, master = get_testnet_clients()
    sz_map = {u["name"]: int(u["szDecimals"]) for u in info.meta()["universe"]}
    mids = {k: float(v) for k, v in info.all_mids().items()}
    remaining = []
    for _ in range(2):
        positions = _exchange_positions(info, master)
        for coin, pos in positions.items():
            szi = float(pos["szi"])
            sdec = sz_map.get(coin, 4)
            is_buy_close = szi < 0
            px = format_price(mids.get(coin, float(pos["entryPx"])) * (1.03 if is_buy_close else 0.97), sdec)
            try:
                aex.order(coin, is_buy_close, format_size(abs(szi), sdec), px, {"limit": {"tif": "Ioc"}}, reduce_only=True)
            except Exception:
                pass
        if not positions:
            break
        time.sleep(0.6)
        remaining = list(_exchange_positions(info, master).keys())
    if remaining:
        return False, remaining
    try:
        _cancel_all_orders(aex, info, master)
    except Exception:
        pass
    return True, []


def stop_hl_bot(flatten=True):
    STOP_FILE.write_text(f"HL testnet stopped via widget at {utc_iso()}\n", encoding="utf-8")
    flat_ok, remaining = (True, [])
    if flatten:
        try:
            flat_ok, remaining = _flatten_now()
        except Exception as e:
            flat_ok, remaining = False, [f"err:{str(e)[:60]}"]
    # Keep launchd loop alive (it retries _panic_flatten every 30s on STOP file) if still non-flat.
    if flat_ok:
        _run(["launchctl", "bootout", f"{_domain()}/{HL_LABEL}"])
        _run(["launchctl", "disable", f"{_domain()}/{HL_LABEL}"])
    conn = storage.connect()
    try:
        storage.log_signal(conn, HALT_MODULE, None, "HL_TN_BOT_STOP", "stopped_flat" if flat_ok else f"flatten_retrying ({','.join(remaining)})", "widget action")
    finally:
        conn.close()
    return flat_ok, remaining


def start_hl_bot():
    STOP_FILE.unlink(missing_ok=True)
    write_hl_plist()
    _run(["launchctl", "enable", f"{_domain()}/{HL_LABEL}"])
    if hl_automation_state()["loaded"]:
        _run(["launchctl", "bootout", f"{_domain()}/{HL_LABEL}"])
        for _ in range(20):
            if not hl_automation_state()["loaded"]:
                break
            time.sleep(0.25)
    rc, out = _run(["launchctl", "bootstrap", _domain(), str(HL_PLIST_PATH)])
    if rc != 0 and "already bootstrapped" not in out.lower():
        time.sleep(0.6)
        _run(["launchctl", "bootstrap", _domain(), str(HL_PLIST_PATH)])
    conn = storage.connect()
    try:
        storage.log_signal(conn, HALT_MODULE, None, "HL_TN_BOT_START", "running", "widget action")
    finally:
        conn.close()
    st = hl_automation_state()
    for _ in range(16):
        if st["running"]:
            break
        time.sleep(0.5)
        st = hl_automation_state()
    return st


def _coin_cluster(coin, clusters):
    for name, members in (clusters or {}).items():
        if coin in members:
            return name
    return "other"


def _local_hms(ts_iso):
    try:
        dt = datetime.fromisoformat(str(ts_iso).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%H:%M:%S")
    except Exception:
        return str(ts_iso)[11:19]


def _feed_row(r):
    action = r["action"] or ""
    reason = r["reason"] or ""
    detail = r["detail"] or ""
    if action == "HL_TN_OPEN":
        label, tone = "OPEN", "good"
    elif action == "HL_TN_CLOSE":
        label = "TP HIT" if reason == "take_profit" else ("SL HIT" if reason == "stop_loss" else "CLOSED")
        tone = "good" if reason == "take_profit" else ("bad" if reason == "stop_loss" else "neutral")
    elif action == "HL_TN_SIGNAL":
        label, tone = "SIGNAL", "accent"
    elif action == "HL_TN_REPROTECT":
        label, tone = "SHIELD", "warn" if reason != "ok" else "neutral"
    elif action in ("HL_TN_ERR", "HL_TN_BRACKET_FAIL", "HL_TN_PANIC", "HL_TN_EMERGENCY_CLOSE"):
        label, tone = action.replace("HL_TN_", ""), "bad"
    elif action == "HL_TN_BRACKET":
        label, tone = "BRACKET", "good"
    elif action == "HL_TN_COIN_CLOSE":
        label, tone = "EXIT", "neutral"
    elif action == "HL_TN_SCALE":
        label = "SCALE" if "tranches" in reason else "SCALE?"
        tone = "good" if "tranches" in reason else "warn"
    elif action == "HL_TN_SKIP":
        label, tone = "SKIP", "warn"
    elif action == "HL_TN_BOT_START":
        label, tone, reason = "STARTED", "good", "Bot loop started"
    elif action == "HL_TN_BOT_STOP":
        label, tone = "STOPPED", "warn"
    else:
        label, tone = action.replace("HL_TN_", "") or "EVENT", "neutral"
    body = f"{reason} · {detail}" if detail and detail not in reason else reason
    return {
        "id": int(r["id"]),
        "time": _local_hms(r["ts"]),
        "coin": r["ref"] or "HL",
        "label": label,
        "tone": tone,
        "text": body[:160],
    }


def _cached_max_leverages(info):
    now = time.time()
    conn = storage.connect()
    try:
        raw = storage.kv_get(conn, "hl_max_lev_cache_v1", "")
    finally:
        conn.close()
    if raw:
        try:
            c = json.loads(raw)
            if now - float(c.get("ts", 0)) < 3600 and isinstance(c.get("map"), dict):
                return c["map"]
        except Exception:
            pass
    out = {k: int(v) for k, v in _max_leverages(info).items()}
    conn = storage.connect()
    try:
        storage.kv_set(conn, "hl_max_lev_cache_v1", json.dumps({"ts": now, "map": out}))
    finally:
        conn.close()
    return out


def _cached_closes(info, watch_coins, refresh=True, ttl_sec=30.0):
    now = time.time()
    cached = {}
    conn = storage.connect()
    try:
        raw = storage.kv_get(conn, "hl_candles_cache_v1", "")
    finally:
        conn.close()
    if raw:
        try:
            c = json.loads(raw)
            if now - float(c.get("ts", 0)) < ttl_sec and isinstance(c.get("closes"), dict):
                cached = c["closes"]
                return {coin: cached.get(coin, []) for coin in watch_coins}
        except Exception:
            pass
    if not refresh:
        return {coin: [] for coin in watch_coins}

    def _fetch_candles(coin):
        try:
            now_ms = int(now * 1000)
            cs = info.candles_snapshot(coin, "1m", now_ms - 90 * 60 * 1000, now_ms)
            return coin, [float(c["c"]) for c in cs if int(c["t"]) + 60000 <= now_ms]
        except Exception:
            return coin, []

    closes_map = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for coin, closes in ex.map(_fetch_candles, watch_coins):
            closes_map[coin] = closes
    conn = storage.connect()
    try:
        storage.kv_set(conn, "hl_candles_cache_v1", json.dumps({"ts": now, "closes": closes_map}))
    finally:
        conn.close()
    return closes_map


def build_hl_snapshot(refresh=True):
    cfg = load_config().get("hyperliquid_testnet", {})
    aex, info, master = get_testnet_clients()
    clusters = cfg.get("correlation_clusters", {})
    watch_coins = list(cfg.get("watch_coins", ["BTC", "ETH"]))
    cap = float(cfg.get("virtual_capital_usd", 80.0))

    err_note = ""
    try:
        ust = info.user_state(master)
    except Exception as e:
        ust = {"marginSummary": {"accountValue": "0"}, "assetPositions": []}
        err_note = str(e)[:80]

    testnet_usdc = None
    testnet_usdc_hold = 0.0
    try:
        spot = info.spot_user_state(master)
        for b in spot.get("balances", []):
            if b.get("coin") == "USDC":
                testnet_usdc = float(b.get("total", 0))
                testnet_usdc_hold = float(b.get("hold", 0) or 0)
    except Exception:
        pass

    positions_raw = [p["position"] for p in ust.get("assetPositions", []) if abs(float(p["position"]["szi"])) > 0]
    pos_map = {p["coin"]: p for p in positions_raw}
    open_coins = list(pos_map.keys())

    frontend_orders = []
    try:
        frontend_orders = info.frontend_open_orders(master)
    except Exception:
        pass

    try:
        max_lev_map = _cached_max_leverages(info)
    except Exception:
        max_lev_map = {}

    mids = {}
    try:
        mids = {k: float(v) for k, v in info.all_mids().items()}
    except Exception:
        pass

    closes_map = _cached_closes(info, watch_coins, refresh=refresh)

    # DB state
    conn = storage.connect()
    try:
        ensure_tables(conn)
        open_rows = {r["coin"]: dict(r) for r in conn.execute("SELECT * FROM hl_testnet_trades WHERE status='OPEN'").fetchall()}
        closed_rows = [dict(r) for r in conn.execute("SELECT * FROM hl_testnet_trades WHERE status='CLOSED' ORDER BY id DESC LIMIT 20").fetchall()]
        realized_all = float(conn.execute("SELECT COALESCE(SUM(pnl),0) FROM hl_testnet_trades WHERE status='CLOSED'").fetchone()[0] or 0)
        closed_cnt, wins = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),0) FROM hl_testnet_trades WHERE status='CLOSED'"
        ).fetchone()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        realized_day = float(conn.execute(
            "SELECT COALESCE(SUM(pnl),0) FROM hl_testnet_trades WHERE status='CLOSED' AND closed_at LIKE ?",
            (today + "%",),
        ).fetchone()[0] or 0)
        feed_rows = conn.execute(
            "SELECT id, ts, ref, action, reason, detail FROM signal_log WHERE module=? ORDER BY id DESC LIMIT 35",
            (HALT_MODULE,),
        ).fetchall()
        now_ts = datetime.now(timezone.utc).timestamp()
        upnl = sum(float(p.get("unrealizedPnl") or 0) for p in positions_raw)
        eq = cap + realized_all + upnl
        peak = max(float(storage.kv_get(conn, "hl_tn_peak_equity", cap) or cap), eq)
        margin_used = sum(float(p.get("marginUsed") or 0) for p in positions_raw)
        total_open_risk = 0.0

        positions = []
        for p in positions_raw:
            coin = p["coin"]
            szi = float(p["szi"])
            size = abs(szi)
            side = "BUY" if szi > 0 else "SELL"
            entry = float(p["entryPx"])
            pval = abs(float(p.get("positionValue") or size * entry))
            mark = pval / size if size else entry
            lev_info = p.get("leverage") or {}
            lev = float(lev_info.get("value") or cfg.get("leverage", 5.0))
            m_used = float(p.get("marginUsed") or (pval / lev if lev else 0))
            up = float(p.get("unrealizedPnl") or 0)
            liq = float(p["liquidationPx"]) if p.get("liquidationPx") is not None else None
            from .hl_portfolio import classify_coin_orders, entry_relative_pcts
            sls, tps, _entries = classify_coin_orders(frontend_orders, coin)
            ex_sl = float(sls[0]["triggerPx"]) if sls else None
            ex_tp = float(tps[0]["triggerPx"]) if tps else None
            tp_locked = bool(tps and (not tps[0].get("isMarket", True) or "Limit" in str(tps[0].get("orderType", ""))))
            db_row = open_rows.get(coin)
            sl_px = ex_sl if ex_sl is not None else (float(db_row["sl_price"]) if db_row and db_row.get("sl_price") else None)
            tp_px = ex_tp if ex_tp is not None else (float(db_row["tp_price"]) if db_row and db_row.get("tp_price") else None)
            pcts = entry_relative_pcts(entry, side, sl_px, tp_px, liq)
            risk_usd = abs(entry - sl_px) * size if sl_px else pval * float(cfg.get("min_stop_bps", 30)) / 10000.0
            total_open_risk += risk_usd
            age_min = None
            if db_row and db_row.get("open_ts_ms"):
                age_min = max(0.0, (now_ts * 1000 - int(db_row["open_ts_ms"])) / 60000.0)
            m_info = (cfg.get("mandates") or {}).get(coin) or {}
            from .hl_portfolio import pyramid_spec
            pyr = pyramid_spec(m_info)
            tranches = None
            max_tranches = (1 + pyr["max_adds"]) if pyr else None
            if pyr and db_row and db_row.get("open_ts_ms"):
                try:
                    st_p = json.loads(storage.kv_get(conn, f"hl_tn_pyr_{coin}", "") or "{}")
                    if int(st_p.get("open_ts_ms", 0)) == int(db_row["open_ts_ms"]):
                        tranches = min(max_tranches, 1 + int(st_p.get("adds_done", 0)))
                    else:
                        tranches = 1
                except Exception:
                    tranches = 1
            positions.append({
                "coin": coin,
                "side": side,
                "size": size,
                "entry_price": entry,
                "mark_price": mark,
                "notional": round(pval, 2),
                "leverage": lev,
                "margin_used": round(m_used, 2),
                "upnl": round(up, 4),
                "roe_pct": round(up / m_used * 100, 2) if m_used > 0 else 0.0,
                "liq_px": liq,
                "liq_dist_pct": abs(pcts["liq_pct"]) if pcts["liq_pct"] is not None else None,
                "liq_pct": pcts["liq_pct"],
                "sl_price": sl_px,
                "tp_price": tp_px,
                "sl_dist_pct": pcts["sl_pct"],
                "tp_dist_pct": pcts["tp_pct"],
                "sl_pct": pcts["sl_pct"],
                "tp_pct": pcts["tp_pct"],
                "risk_usd": round(risk_usd, 3),
                "cluster": _coin_cluster(coin, clusters),
                "age_min": round(age_min, 1) if age_min is not None else None,
                "protected": bool(sls and tps),
                "tp_locked": tp_locked,
                "strategy": (db_row.get("strategy") if db_row and db_row.get("strategy") else m_info.get("label", "Mandate")),
                "pyramid": bool(pyr),
                "tranches": tranches,
                "max_tranches": max_tranches,
            })

        closed_out = []
        for r in closed_rows:
            closed_out.append({
                "id": int(r["id"]),
                "coin": r["coin"],
                "side": r["side"],
                "size": float(r["size"]),
                "entry_price": float(r["entry_price"]),
                "exit_price": float(r["exit_price"]) if r["exit_price"] is not None else None,
                "pnl": float(r["pnl"]) if r["pnl"] is not None else 0.0,
                "leverage": float(r["leverage"]),
                "close_reason": r["close_reason"] or "",
                "time": _local_hms(r["closed_at"]) if r.get("closed_at") else "",
            })

        # Cluster occupancy
        cluster_open = {}
        for c in open_coins:
            cl = _coin_cluster(c, clusters)
            cluster_open[cl] = cluster_open.get(cl, 0) + 1
        max_open = int(cfg.get("max_open_positions", 2))
        cluster_cap = int(cfg.get("cluster_max_positions", 1))
        cluster_max_pos = cluster_cap

        watch = []
        ef_span = int(cfg.get("ema_fast", 12))
        es_span = int(cfg.get("ema_slow", 48))
        for coin in watch_coins:
            closes = closes_map.get(coin) or []
            price = mids.get(coin) or (closes[-1] if closes else float(pos_map.get(coin, {}).get("entryPx") or 0))
            if coin in pos_map:
                mark_str = pos_map[coin].get("positionValue")
                sz = abs(float(pos_map[coin]["szi"]))
                if mark_str and sz:
                    price = abs(float(mark_str)) / sz
                elif mids.get(coin):
                    price = mids[coin]
            gap_bps = None
            trend = "FLAT"
            if len(closes) >= es_span + 2:
                ef = ema_series(closes[-120:], ef_span)[-1]
                es = ema_series(closes[-120:], es_span)[-1]
                gap_bps = round((ef - es) / price * 10000.0, 1) if price else 0.0
                trend = "BULL" if ef > es else ("BEAR" if ef < es else "FLAT")
            chg_pct = None
            spark = []
            if len(closes) >= 2:
                ref_c = closes[max(0, len(closes) - 31)]
                chg_pct = round((price / ref_c - 1) * 100, 2) if ref_c and price else 0.0
                spark = closes[-32:]
            cd_left = max(0, int(float(storage.kv_get(conn, f"hl_tn_cd_{coin}", "0") or 0) - now_ts))
            cl = _coin_cluster(coin, clusters)
            pending_coins = {pr[0] for pr in conn.execute("SELECT coin FROM hl_testnet_pending WHERE status='PENDING'").fetchall()}
            if coin in pos_map:
                state = "OPEN"
            elif coin in pending_coins:
                state = "ORDER"
            elif cd_left > 0:
                state = "COOLDOWN"
            elif max_open > 0 and len(open_coins) >= max_open:
                state = "MAX POS"
            elif clusters and cluster_cap > 0 and cluster_open.get(cl, 0) >= cluster_cap:
                state = "SLOT FULL"
            else:
                state = "SCANNING"
            m_info = (cfg.get("mandates") or {}).get(coin) or {}
            m_dir = m_info.get("direction", "both")
            m_st = m_info.get("stop", {})
            st_txt = f"{int(m_st['bps'])}bp SL" if m_st.get("mode") == "fixed" and m_st.get("bps") else "ATR SL"
            from .hl_portfolio import pyramid_spec as _pspec
            mp = _pspec(m_info)
            if mp:
                m_desc = f"{m_info.get('tf_min', 1)}m · {m_dir.upper()} · {st_txt} · Taste×{1 + mp['max_adds']} TP {float(m_info.get('tp_rr', 3)):g}R"
            else:
                m_desc = f"{m_info.get('tf_min', 1)}m · {m_dir.upper()} · {st_txt} · TP {float(m_info.get('tp_rr', 2)):g}R"
            watch.append({
                "coin": coin,
                "price": price,
                "chg_pct": chg_pct,
                "ema_fast": ef_span,
                "ema_slow": es_span,
                "ema_gap_bps": gap_bps,
                "trend": trend,
                "max_lev": int(max_lev_map.get(coin, 5) or 5),
                "cluster": cl,
                "state": state,
                "cooldown_sec": cd_left,
                "spark": spark,
                "strategy": m_info.get("label", "Mandate"),
                "mandate_desc": m_desc,
                "entry_mode": m_info.get("entry_mode", "maker"),
                "mandate_lev": float(m_info.get("leverage", 5)),
            })

        feed = [_feed_row(r) for r in feed_rows]

        halted = storage.is_halted(conn, HALT_MODULE)
        # In unified account mode all mock USDC sits in spot and perp marginSummary.accountValue is 0;
        # mock account equity is unified spot USDC total plus open unrealized PnL.
        mock_equity = (testnet_usdc + upnl) if testnet_usdc is not None else None
        mock_free_usdc = max(0.0, testnet_usdc - max(testnet_usdc_hold, margin_used)) if testnet_usdc is not None else None
        payload = {
            "updated_at": utc_iso(),
            "network": "TESTNET",
            "wallet": master,
            "stopped": STOP_FILE.exists(),
            "halted": halted,
            "halt_reason": (storage.kv_get(conn, f"{HALT_MODULE}_halt_reason", "") or "Risk halt active") if halted else "",
            "automation": hl_automation_state(),
            "port": {
                "equity": round(eq, 2),
                "sleeve_equity": round(eq, 2),
                "virtual_capital": cap,
                "mock_equity": round(mock_equity, 4) if mock_equity is not None else None,
                "mock_free_usdc": round(mock_free_usdc, 4) if mock_free_usdc is not None else None,
                "peak_equity": round(peak, 2),
                "drawdown_usd": round(max(0.0, peak - eq), 4),
                "realized_pnl": round(realized_all, 4),
                "unrealized_pnl": round(upnl, 4),
                "daily_realized_pnl": round(realized_day, 4),
                "daily_loss_limit_usd": float(cfg.get("daily_loss_limit_usd", 4.0)),
                "max_drawdown_usd": float(cfg.get("max_drawdown_usd", 24.0)),
                "testnet_usdc": testnet_usdc,
                "margin_used": round(margin_used, 2),
                "open_risk_usd": round(total_open_risk, 3),
                "open_count": len(open_coins),
                "max_open_positions": max_open,
            },
            "limits": {
                "leverage": float(cfg.get("leverage", 5.0)),
                "max_leverage": float(cfg.get("max_leverage", 10.0)),
                "max_margin_per_position_usd": float(cfg.get("max_margin_per_position_usd", 20.0)),
                "risk_per_trade_usd": float(cfg.get("risk_per_trade_usd", 1.2)),
                "max_risk_per_trade_usd": float(cfg.get("max_risk_per_trade_usd", 2.5)),
                "cluster_max_positions": cluster_max_pos,
                "cluster_open": cluster_open,
            },
            "totals": {
                "closed_count": int(closed_cnt or 0),
                "wins": int(wins or 0),
                "realized_pnl": round(realized_all, 4),
            },
            "positions": positions,
            "watch": watch,
            "closed": closed_out,
            "feed": feed,
            "error_note": err_note,
        }
        try:
            from .hl_shadow_lab import build_shadow_summary
            payload["shadow"] = build_shadow_summary(conn)
        except Exception as e:
            payload["shadow"] = {"error": str(e)[:120], "sleeves": [], "realized_pnl": 0.0, "upnl_total": 0.0, "open_count": 0, "pending_count": 0, "closed_count": 0, "note": "", "updated_at": utc_iso()}
        storage.kv_set(conn, "hl_widget_cache_json", json.dumps(payload))
        return payload
    finally:
        conn.close()


def perform_hl_action(action):
    warning = ""
    if action == "toggle-on":
        start_hl_bot()
    elif action in ("toggle-off", "flatten"):
        ok, remaining = stop_hl_bot(flatten=True)
        if not ok:
            warning = f"Flatten retrying on open positions ({', '.join(remaining)}); bot loop stays on STOP to finish closing."
    else:
        raise ValueError(f"Unknown HL widget action: {action}")
    snap = build_hl_snapshot(refresh=True)
    snap["action_warning"] = warning
    return snap
