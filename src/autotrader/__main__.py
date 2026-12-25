import argparse
import os
import sys
import time

from .config import DATA_DIR, load_config, stop_file_exists
from . import storage
from .paper_hl import get_unified_usdc, hl_paper_tick, hl_state, _post_hl
from .paper_pm import scan_pm


def print_pm_summary(results, port, placed):
    print(f"\nPM paper equity: ${port['equity']:.2f} | realized: ${port['realized_pnl']:+.2f} | unrealized: ${port['unrealized_pnl']:+.2f} | open exposure: ${port['open_exposure_total']:.2f}")
    top = sorted(results, key=lambda x: -x["edge"])[:15]
    print(f"{'League':7} {'Edge':>6} {'Model':>6} {'LmtPx':>6} {'B/A':>11} {'Stk$':>5}  Question / decision")
    for c in top:
        bb = c["price"]
        ba = round(bb + c["spread"], 4)
        q = (c["question"][:38] + "…") if len(c["question"]) > 39 else c["question"]
        print(f"{c['league'][:7]:7} {c['edge']:>+6.3f} {c['model_prob']:>6.3f} {bb:>6.3f} {str(bb)+'/'+str(ba):>11} {c['stake']:>5.2f}  {q} [{c['decision']}]")
    if not results:
        print("No eligible candidates in the current model+scope filters.")


def cmd_report(conn, cfg):
    pm_cfg = cfg["polymarket"]
    hl_cfg = cfg["hyperliquid"]
    open_pm = conn.execute("SELECT * FROM pm_orders WHERE status IN ('OPEN','FILLED') ORDER BY id DESC").fetchall()
    settled = conn.execute("SELECT * FROM pm_orders WHERE status='SETTLED'").fetchall()
    realized = sum(r["pnl"] or 0 for r in settled)
    clvs = [r["clv"] for r in conn.execute("SELECT clv FROM pm_orders WHERE clv IS NOT NULL").fetchall()]
    print("=== POLYMARKET (paper) ===")
    print(f"Initial bankroll: ${pm_cfg['bankroll_initial_usd']:.2f} | Settled PnL: ${realized:+.2f} | Settled bets: {len(settled)} | Avg CLV: {((sum(clvs)/len(clvs)) if clvs else 0):+.4f}")
    print(f"Halted: {storage.is_halted(conn, 'pm')} | Halt reason: {storage.kv_get(conn, 'pm_halt_reason', '-')}")
    for r in open_pm:
        print(f"  [{r['status']:6}] {r['question'][:45]:45} @ {r['price']:.3f} x{r['shares']:g} (${r['stake']:.2f}) model={r['model_prob']:.3f} clv={r['clv']}")

    print("\n=== POLYMARKET (LIVE, session key) ===")
    try:
        live_rows = conn.execute("SELECT * FROM live_orders WHERE status IN ('LIVE','FILLED') ORDER BY id DESC").fetchall()
        live_settled = conn.execute("SELECT * FROM live_orders WHERE status='SETTLED'").fetchall()
        live_clv = [r["clv"] for r in conn.execute("SELECT clv FROM live_orders WHERE clv IS NOT NULL").fetchall()]
        live_pnl = sum(r["pnl"] or 0 for r in live_settled)
        print(f"Realized PnL: ${live_pnl:+.2f} | Settled: {len(live_settled)} | Avg CLV: {((sum(live_clv)/len(live_clv)) if live_clv else 0):+.4f}")
        for r in live_rows[:20]:
            print(f"  [{r['status']:6}] {str(r['question'])[:45]:45} @ {r['price']:.2f} matched={r['size_matched']:g}/{r['shares']:g} clv={r['clv']}")
    except Exception as e:
        print(f"  live_orders read error: {e}")

    print("\n=== HYPERLIQUID (paper) ===")
    hl_trades = conn.execute("SELECT * FROM hl_trades ORDER BY id DESC LIMIT 15").fetchall()
    closed = [t for t in hl_trades if t["status"] == "CLOSED"]
    print(f"Paper capital: ${hl_cfg['paper_capital_usd']:.2f} | Halted: {storage.is_halted(conn, 'hl')} | Halt reason: {storage.kv_get(conn, 'hl_halt_reason', '-')}")
    for t in hl_trades:
        print(f"  [{t['status']:6}] {t['coin']} {t['side']} px={t['entry_price']} size={t['size']} SL={t['sl_price']:.2f} TP={t['tp_price']:.2f} pnl={t['pnl']} {t['close_reason'] or ''}")

    print("\n=== RECENT RISK / UNIVERSE REJECTIONS ===")
    rej = conn.execute("SELECT ts, module, action, reason FROM signal_log WHERE action IN ('SKIP_UNIVERSE','HALT') OR reason LIKE '%cap%' OR reason LIKE '%halt%' ORDER BY id DESC LIMIT 12").fetchall()
    for r in rej:
        print(f"  {r['ts'][:19]} [{r['module']}] {r['action']}: {r['reason']}")
    print(f"\nSTOP file present: {stop_file_exists()} (create data/STOP or run `python -m autotrader stop` to halt immediately)")


def _print_live_summary(results, port, placed, preflight):
    print("\n=== PM LIVE PREFLIGHT (Deposit Wallet + Session Key) ===")
    print(f"Wallet: {preflight['wallet']} (type={preflight['wallet_type']})")
    for label, ok, detail in preflight["checks"]:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}: {detail}")
    if "cash_usd" in port:
        print(f"Live equity: ${port.get('equity',0):.2f} (cash ${port.get('cash_usd',0):.2f} + positions ${port.get('positions_value',0):.2f}) | peak ${port.get('peak_equity',0):.2f}")
        print(f"Exposure: ${port.get('open_exposure_total',0):.2f} across {port.get('open_count',0)} slots ({port.get('active_positions',0)} pos, {port.get('live_open_orders',0)} open orders)")
    if port.get("order_budget"):
        b = port["order_budget"]
        print(f"Filled-bet budget: {b['day_used']}/{b['day_cap']} today | {b['week_used']}/{b['week_cap']} this ISO week")
    if port.get("attempt_budget"):
        ab = port["attempt_budget"]
        print(f"Order-attempt safety budget: {ab['day_used']}/{ab['day_cap']} today | {ab['week_used']}/{ab['week_cap']} this ISO week")
    elif "error" in port:
        print(f"Portfolio read error (fail-closed): {port['error']}")
    print(f"\nTop candidates ({len(placed)} placed this run):")
    top = sorted(results, key=lambda x: -x.get("edge", 0))[:15]
    for c in top:
        q = (c["question"][:38] + "…") if len(c["question"]) > 39 else c["question"]
        print(f"  {c['league'][:7]:7} edge {c.get('edge',0):+6.3f} px {c['limit_price']:.2f} x{c['shares']:.0f}  {q} [{c['decision']}]")
    if not results:
        print("  (no candidates in scope — off-season or window filters)")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autotrader")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan")
    sub.add_parser("report")
    sub.add_parser("paper-once")
    p_loop = sub.add_parser("paper-loop")
    p_loop.add_argument("--interval", type=int, default=30)

    sub.add_parser("pm-session-keygen").add_argument("--force", action="store_true")
    p_owner = sub.add_parser("pm-owner")
    p_owner.add_argument("action", choices=["deploy", "approve", "transfer-pusd", "authorize", "revoke", "redeem"])
    p_owner.add_argument("--wallet", default="")
    p_owner.add_argument("--amount", type=float, default=0.0)
    p_owner.add_argument("--from-wallet", default="")
    p_owner.add_argument("--to-wallet", default="")
    p_owner.add_argument("--session-address", default="")
    p_owner.add_argument("--confirm", default="")
    sub.add_parser("pm-preflight")
    sub.add_parser("pm-live-dry")
    p_lo = sub.add_parser("pm-live-once")
    p_lo.add_argument("--confirm", default="")
    p_ll = sub.add_parser("pm-live-loop")
    p_ll.add_argument("--interval", type=int, default=60)
    p_ll.add_argument("--confirm", default="")
    sub.add_parser("pm-status-json")
    sub.add_parser("pm-portfolio-refresh")
    p_wa = sub.add_parser("pm-widget-action")
    p_wa.add_argument("action", choices=["stop", "resume", "toggle-on", "toggle-off", "dismiss", "dismiss-all"])
    p_wa.add_argument("--order-id", default=None)
    p_au = sub.add_parser("pm-automation")
    p_au.add_argument("action", choices=["status", "start", "stop", "install"])
    sub.add_parser("hl-status-json")
    sub.add_parser("key-status")
    p_vpl = sub.add_parser("venue-paper-loop")
    p_vpl.add_argument("--once", action="store_true")
    p_vs = sub.add_parser("venue-paper-status")
    p_vs.add_argument("--venue", default="")
    p_va = sub.add_parser("venue-paper-action")
    p_va.add_argument("venue")
    p_va.add_argument("action", choices=["toggle-on", "toggle-off", "flatten"])
    p_hwa = sub.add_parser("hl-widget-action")
    p_hwa.add_argument("action", choices=["toggle-on", "toggle-off", "flatten"])

    sub.add_parser("stop")
    sub.add_parser("resume")
    p_reset = sub.add_parser("reset-halt")
    p_reset.add_argument("--module", choices=["pm", "hl", "all"], default="all")
    p_reset.add_argument("--confirm", required=True)
    p_hlbal = sub.add_parser("wallet-balance")
    p_hlbal.add_argument("--address", default="")
    args = parser.parse_args(argv)

    if args.cmd == "pm-session-keygen":
        from .envfile import load_env, write_env_updates
        from .polymarket.owner_admin import address_from_private_key, generate_session_keypair
        vals = load_env()
        if vals.get("PM_SESSION_PRIVATE_KEY") and not args.force:
            addr = address_from_private_key(vals["PM_SESSION_PRIVATE_KEY"])
            print(f"An existing PM_SESSION_PRIVATE_KEY is already in .env (public address {addr}). Pass --force to replace it.")
            return 0
        pub, priv = generate_session_keypair()
        write_env_updates({"PM_SESSION_PRIVATE_KEY": priv if priv.startswith("0x") else "0x" + priv})
        print("Generated fresh session EOA and wrote PM_SESSION_PRIVATE_KEY to .env (chmod 600). Private key NOT printed.")
        print(f"Session public address (authorize THIS address on Deposit Wallet): {pub}")
        return 0

    if args.cmd == "key-status":
        from .keychain import key_status_json
        print(key_status_json())
        return 0

    if args.cmd == "venue-paper-loop":
        if args.once:
            from .venue_paper import tick_venue_paper
            conn = storage.connect()
            out = {v: tick_venue_paper(conn, v, load_config()) for v in ("dydx", "aster", "lighter")}
            import json as _j
            print(_j.dumps(out))
            conn.close()
            return 0
        from .venue_paper import run_venue_paper_loop
        run_venue_paper_loop()
        return 0

    if args.cmd == "venue-paper-status":
        from .venue_paper import build_venue_snapshot
        conn = storage.connect()
        cfg = load_config()
        vids = [args.venue] if args.venue else list((cfg.get("perp_venues") or {"dydx": {}, "aster": {}, "lighter": {}}).keys())
        out = {v: build_venue_snapshot(conn, v, cfg) for v in vids}
        conn.close()
        import json as _j
        print(_j.dumps(out[args.venue] if args.venue else {"venues": out}))
        return 0

    if args.cmd == "venue-paper-action":
        from .venue_paper import perform_venue_action
        conn = storage.connect()
        out = perform_venue_action(conn, args.venue, args.action)
        conn.close()
        import json as _j
        print(_j.dumps(out))
        return 0

    if args.cmd == "pm-owner":
        from .polymarket import owner_admin as oa
        try:
            if args.action == "deploy":
                out = oa.deploy_deposit_wallet(args.wallet or None)
            elif args.action == "approve":
                out = oa.approve_trading()
            elif args.action == "transfer-pusd":
                out = oa.transfer_pusd(args.amount, from_wallet=args.from_wallet, to_wallet=args.to_wallet or None, confirm=(args.confirm == "TRANSFER"))
            elif args.action == "authorize":
                out = oa.authorize_session(args.session_address or None)
            elif args.action == "revoke":
                out = oa.revoke_session(args.session_address or None)
            elif args.action == "redeem":
                out = oa.redeem_resolved(args.wallet or None)
            print(out)
            return 0
        except Exception as e:
            print(f"pm-owner {args.action} failed: {e}", file=sys.stderr)
            return 1

    if args.cmd == "pm-preflight":
        from .polymarket.live_client import get_session_client
        from .live_pm import preflight_info
        try:
            client = get_session_client()
            info = preflight_info(client, load_config()["polymarket"])
            client.close()
        except Exception as e:
            print(f"Preflight setup error: {e}")
            return 1
        print(f"Wallet: {info['wallet']} | wallet_type: {info['wallet_type']}")
        for label, ok, detail in info["checks"]:
            print(f"  [{'PASS' if ok else 'FAIL'}] {label}: {detail}")
        print("ALL GREEN — ready for pm-live-dry / pm-live-once." if info["all_green"] else "NOT READY — fix FAIL items before live trading.")
        return 0 if info["all_green"] else 1

    if args.cmd == "stop":
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / "STOP").write_text("manual stop\n")
        print("STOP file created at data/STOP — new entries halted.")
        try:
            from .polymarket.live_client import cancel_all_own_orders, get_session_client
            client = get_session_client()
            canceled = cancel_all_own_orders(client)
            client.close()
            print(f"Session-key cancel_all executed on Polymarket: {len(canceled)} orders canceled.")
        except Exception as e:
            print(f"(Best-effort live cancel skipped: {str(e)[:120]})")
        return 0
    if args.cmd == "resume":
        p = DATA_DIR / "STOP"
        if p.exists():
            p.unlink()
        print("STOP file removed (sticky risk halts still require reset-halt).")
        return 0
    if args.cmd == "pm-status-json":
        import json
        from .live_status import build_status_snapshot
        print(json.dumps(build_status_snapshot(fast=True), ensure_ascii=False))
        return 0
    if args.cmd == "hl-status-json":
        import json
        from .hl_status import build_hl_snapshot
        print(json.dumps(build_hl_snapshot(refresh=True), ensure_ascii=False))
        return 0
    if args.cmd == "hl-widget-action":
        import json
        from .hl_status import perform_hl_action
        print(json.dumps(perform_hl_action(args.action), ensure_ascii=False))
        return 0
    if args.cmd == "pm-portfolio-refresh":
        from .live_status import _refresh_live_portfolio
        conn = storage.connect()
        try:
            storage.kv_set(conn, "pm_live_port_last_refresh_ts", "0")
            _refresh_live_portfolio(conn, load_config()["polymarket"], maintain=False)
        finally:
            conn.close()
        return 0

    if args.cmd in ("pm-automation", "pm-widget-action"):
        import json
        from .automation import automation_state, start_automation, stop_automation
        from .live_status import build_status_snapshot
        if args.cmd == "pm-automation":
            if args.action in ("install", "start"):
                out = start_automation()
            elif args.action == "stop":
                out = stop_automation()
            else:
                out = automation_state()
            print(json.dumps(out))
            return 0

        def _session_cancel_all():
            try:
                from .polymarket.live_client import cancel_all_own_orders, get_session_client
                c = get_session_client()
                try:
                    return len(cancel_all_own_orders(c))
                finally:
                    c.close()
            except Exception:
                return -1

        act = args.action
        if act in ("dismiss", "dismiss-all"):
            from .live_status import dismiss_history
            c = storage.connect()
            try:
                dismiss_history(c, order_ids=[args.order_id] if args.order_id else None, dismiss_all=(act == "dismiss-all"))
            finally:
                c.close()
            print(json.dumps(build_status_snapshot(fast=True), ensure_ascii=False))
            return 0
        stop_p = DATA_DIR / "STOP"
        if act in ("stop", "toggle-off"):
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            stop_p.write_text("stopped via kill switch / widget\n")
            canceled = _session_cancel_all()
            if act == "toggle-off":
                stop_automation()
            snap = build_status_snapshot()
            snap["action_result"] = {"action": act, "canceled": canceled}
        else:
            if stop_p.exists():
                stop_p.unlink()
            if act == "toggle-on":
                start_automation()
            snap = build_status_snapshot()
            snap["action_result"] = {"action": act}
        print(json.dumps(snap, ensure_ascii=False))
        return 0

    if args.cmd == "wallet-balance":
        addr = (args.address or os.environ.get("HL_MASTER_ADDRESS", "")).strip()
        if not addr:
            print("Pass --address <0x wallet> or set HL_MASTER_ADDRESS.", file=sys.stderr)
            return 2
        cfg = load_config()
        usdc = get_unified_usdc(cfg["hyperliquid"]["api_url"], addr)
        print(f"Unified account USDC collateral (from spot state): ${usdc:.4f}")
        return 0

    cfg = load_config()
    conn = storage.connect()

    if args.cmd == "reset-halt":
        if args.confirm != "RESET":
            print("Refusing reset: pass --confirm RESET", file=sys.stderr)
            return 2
        mods = ["pm", "hl"] if args.module == "all" else [args.module]
        for m in mods:
            storage.kv_set(conn, f"{m}_halted", "0")
        print(f"Reset sticky halts for: {mods}")
        return 0

    if args.cmd == "report":
        cmd_report(conn, cfg)
        return 0

    if args.cmd == "scan":
        results, port, _ = scan_pm(conn, cfg, place=False)
        print_pm_summary(results, port, [])
        return 0

    if args.cmd == "paper-once":
        results, port, placed = scan_pm(conn, cfg, place=True)
        print_pm_summary(results, port, placed)
        h = hl_paper_tick(conn, cfg)
        print("HL paper tick:", h or "no new position (warming up or gates closed)")
        return 0

    if args.cmd == "paper-loop":
        print(f"Starting paper loop every {args.interval}s. Create data/STOP or run `stop` to halt.")
        while True:
            if not stop_file_exists():
                try:
                    results, port, placed = scan_pm(conn, cfg, place=True)
                    if placed:
                        print(f"[{time.strftime('%H:%M:%S')}] PM placed {len(placed)} paper orders")
                    hl_paper_tick(conn, cfg)
                    storage.cleanup_signal_log(conn)
                except Exception as e:
                    print(f"[{time.strftime('%H:%M:%S')}] loop error (continuing): {e}", flush=True)
            time.sleep(args.interval)

    if args.cmd in ("pm-live-dry", "pm-live-once", "pm-live-loop"):
        from .live_pm import maintain_live, scan_live_pm
        from .polymarket.live_client import get_session_client
        try:
            client = get_session_client()
        except Exception as e:
            print(f"Live client setup failed: {e}", file=sys.stderr)
            return 1
        try:
            if args.cmd == "pm-live-dry":
                results, port, placed, pre = scan_live_pm(conn, cfg, client=client, place=False)
                _print_live_summary(results, port, placed, pre)
                return 0
            if args.cmd == "pm-live-once":
                if args.confirm != "LIVE":
                    print("Refusing real-money order placement. Re-run with --confirm LIVE (or run `pm-live-dry` first).", file=sys.stderr)
                    return 2
                results, port, placed, pre = scan_live_pm(conn, cfg, client=client, place=True, confirm_live="LIVE")
                _print_live_summary(results, port, placed, pre)
                try:
                    from .live_status import build_status_snapshot, save_port_cache
                    save_port_cache(port)
                    build_status_snapshot(conn)
                except Exception:
                    pass
                return 0
            if args.cmd == "pm-live-loop":
                if args.confirm != "LIVE":
                    print("Refusing live loop without --confirm LIVE.", file=sys.stderr)
                    return 2
                print(f"Starting PM LIVE loop every {args.interval}s (max $4/bet, min 5 shares, post-only GTD re-quote; caps 10 filled/day & 40 filled/week; attempt caps in config). Run `stop` to cancel all and halt.", flush=True)
                import signal
                import threading

                tick_budget = float(cfg["polymarket"].get("live_tick_timeout_sec", 180))
                use_alarm = threading.current_thread() is threading.main_thread() and hasattr(signal, "setitimer")

                class _TickTimeout(BaseException):
                    pass

                def _on_tick_alarm(signum, frame):
                    raise _TickTimeout(f"tick exceeded {tick_budget:.0f}s wall-clock budget (aborted fail-closed)")

                if use_alarm:
                    signal.signal(signal.SIGALRM, _on_tick_alarm)
                while True:
                    t_start = time.monotonic()
                    if use_alarm:
                        signal.setitimer(signal.ITIMER_REAL, tick_budget)
                    try:
                        if stop_file_exists() or storage.is_halted(conn, "pm"):
                            maintain_live(conn, cfg, client)
                            print(f"[{time.strftime('%H:%M:%S')}] Stopped/halted — session orders canceled (if any).", flush=True)
                        else:
                            results, port, placed, _ = scan_live_pm(conn, cfg, client=client, place=True, confirm_live="LIVE")
                            elapsed = time.monotonic() - t_start
                            if port.get("error"):
                                eq = port.get("equity")
                                eq_s = f"last cached equity ${eq:.2f}" if eq is not None else "equity unknown"
                                print(f"[{time.strftime('%H:%M:%S')}] tick error (fail-closed, 0 placed, {elapsed:.0f}s): {port['error']} ({eq_s})", flush=True)
                            else:
                                try:
                                    from .live_status import save_port_cache
                                    save_port_cache(port)
                                except Exception:
                                    pass
                                if placed:
                                    print(f"[{time.strftime('%H:%M:%S')}] PLACED {len(placed)} LIVE orders (equity ${port.get('equity',0):.2f}, {elapsed:.0f}s)", flush=True)
                                else:
                                    print(f"[{time.strftime('%H:%M:%S')}] tick ok — equity ${port.get('equity',0):.2f}, exp ${port.get('open_exposure_total',0):.2f}, 0 placed ({elapsed:.0f}s)", flush=True)
                        from .live_status import build_status_snapshot
                        build_status_snapshot(conn, refresh_live=False)
                        storage.cleanup_signal_log(conn)
                    except _TickTimeout as e:
                        print(f"[{time.strftime('%H:%M:%S')}] {e} — reconnecting client next tick", flush=True)
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                        try:
                            client.close()
                        except Exception:
                            pass
                        try:
                            client = get_session_client()
                        except Exception as ce:
                            print(f"[{time.strftime('%H:%M:%S')}] client reconnect failed: {str(ce)[:120]}", flush=True)
                    except Exception as e:
                        print(f"[{time.strftime('%H:%M:%S')}] live loop error (fail-closed, retrying next tick): {str(e)[:160]}", flush=True)
                    finally:
                        if use_alarm:
                            signal.setitimer(signal.ITIMER_REAL, 0)
                    time.sleep(args.interval)
        finally:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
