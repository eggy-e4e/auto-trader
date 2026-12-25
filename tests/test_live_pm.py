import csv
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autotrader import storage
from autotrader.envfile import load_env, parse_env_text, write_env_updates
from autotrader.live_pm import build_live_portfolio
from autotrader.models.tennis import TennisElo, parse_hf_name
from autotrader.polymarket.live_client import (
    SessionConfigError,
    compute_gtd_expiration,
    get_session_client,
    parse_cash_usd,
    place_post_only_buy,
)
from autotrader.polymarket.owner_admin import generate_session_keypair
from autotrader.risk.polymarket import evaluate_bet

PM_CFG = {
    "min_shares": 5, "fixed_shares": 5, "max_stake_usd": 4.0, "max_price": 0.80, "min_price": 0.05,
    "min_liquidity_usd": 5000, "max_spread": 0.03, "max_exposure_per_match_usd": 4.0,
    "max_total_exposure_usd": 25.0, "max_open_positions": 12, "daily_loss_limit_usd": 6.0,
    "max_drawdown_usd": 24.0, "bankroll_initial_usd": 68.3,
    "combos": {"enabled": False, "max_legs": 2, "monthly_budget_usd": 5.0},
}


class TestGtdAndCash(unittest.TestCase):
    def test_gtd_adds_60s_early_expiry_buffer(self):
        exp = compute_gtd_expiration(1000, ttl_minutes=20, game_start_iso=None, cutoff_minutes=45)
        self.assertEqual(exp, 1000 + 20 * 60 + 60)

    def test_gtd_respects_kickoff_cutoff(self):
        from datetime import datetime, timezone, timedelta
        now = int(datetime.now(timezone.utc).timestamp())
        kickoff = (datetime.fromtimestamp(now, tz=timezone.utc) + timedelta(minutes=60)).isoformat()
        exp = compute_gtd_expiration(now, ttl_minutes=20, game_start_iso=kickoff, cutoff_minutes=45)
        clob_expiry = exp - 60
        self.assertAlmostEqual(clob_expiry - now, 15 * 60, delta=5)

    def test_gtd_skips_when_window_too_short_for_clob_minimum(self):
        from datetime import datetime, timezone, timedelta
        now = int(datetime.now(timezone.utc).timestamp())
        kickoff = (datetime.fromtimestamp(now, tz=timezone.utc) + timedelta(minutes=46)).isoformat()
        self.assertIsNone(compute_gtd_expiration(now, ttl_minutes=20, game_start_iso=kickoff, cutoff_minutes=45))

    def test_parse_cash_units(self):
        self.assertAlmostEqual(parse_cash_usd("68304444"), 68.304444)
        self.assertAlmostEqual(parse_cash_usd("0"), 0.0)


class TestLivePortfolio(unittest.TestCase):
    def test_wallet_exposure_no_double_count_and_redeemable_excluded(self):
        positions = [
            {"token_id": "t1", "condition_id": "c1", "current_size": 5.0, "total_cost_usdc": 2.25,
             "current_value": 2.4, "redeemable": False, "status": "OPEN"},
            {"token_id": "t2", "condition_id": "c2", "current_size": 10.0, "total_cost_usdc": 5.0,
             "current_value": 10.0, "redeemable": True, "status": "REDEEMABLE"},
        ]
        open_orders = [
            {"id": "o1", "asset_id": "t3", "condition_id": "c3", "original_size": 10.0, "size_matched": 5.0, "price": 0.50},
        ]
        port = build_live_portfolio(60.0, positions, open_orders, {}, daily_realized_pnl=0.0, peak_prev=80.0)
        self.assertAlmostEqual(port["open_exposure_total"], 4.75)
        self.assertAlmostEqual(port["positions_value"], 12.4)
        self.assertAlmostEqual(port["equity"], 72.4)
        self.assertEqual(port["active_positions"], 1)
        self.assertEqual(port["live_open_orders"], 1)
        self.assertEqual(port["open_count"], 2)
        self.assertAlmostEqual(port["peak_equity"], 80.0)
        self.assertAlmostEqual(port["match_exposure"]["c3"], 2.5)

    def test_drawdown_from_peak_blocks_live_bet(self):
        port = build_live_portfolio(40.0, [], [], {}, daily_realized_pnl=0.0, peak_prev=70.0)
        cand = {"price": 0.45, "shares": 5, "stake": 2.25, "match_key": "m1", "spread": 0.01,
                "liquidity": 50000, "rules_known": True}
        self.assertFalse(evaluate_bet(cand, port, PM_CFG).ok)


class TestEnvFile(unittest.TestCase):
    def test_parse_and_write_permissions_and_override_protection(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / ".env"
            p.write_text("# comment\nPM_SESSION_PRIVATE_KEY=old\nOTHER=keep\n")
            os.chmod(p, 0o644)
            write_env_updates({"PM_SESSION_PRIVATE_KEY": "0xnew", "PM_DEPOSIT_WALLET_ADDRESS": "0x123"}, path=p)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            text = p.read_text()
            self.assertIn("# comment", text)
            self.assertIn("OTHER=keep", text)
            self.assertIn("PM_SESSION_PRIVATE_KEY=0xnew", text)
            vals = parse_env_text('A="quoted"\nexport B=plain\n')
            self.assertEqual(vals, {"A": "quoted", "B": "plain"})
            with mock.patch.dict(os.environ, {"PM_SESSION_PRIVATE_KEY": "existing"}, clear=False):
                load_env(p)
                self.assertEqual(os.environ["PM_SESSION_PRIVATE_KEY"], "existing")


class TestTennisHFMerge(unittest.TestCase):
    def test_parse_hf_multi_initial_and_surname(self):
        self.assertEqual(parse_hf_name("Cerundolo J. M."), ("cerundolo", "j"))
        self.assertEqual(parse_hf_name("De Minaur A."), ("de minaur", "a"))
        self.assertEqual(parse_hf_name("Etcheverry T. M."), ("etcheverry", "t"))

    def test_hf_merge_dedupes_before_cutoff_and_maps_names(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            hdr = ["tourney_id", "tourney_name", "surface", "tourney_level", "tourney_date", "winner_id", "loser_id",
                   "winner_name", "loser_name", "score", "start_time_utc"]
            with (base / "atp_matches_2025.csv").open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(hdr)
                w.writerow(["x", "Madrid", "Clay", "M", "20250105", "100", "200", "Jaume Munar", "Carlos Alcaraz", "6-4 6-4", "2025-01-05T10:00:00Z"])
            with (base / "atp_matches_2026.csv").open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(hdr)
                w.writerow(["y", "Doha", "Hard", "A", "20260210", "100", "300", "Jaume Munar", "Some Player", "6-4 6-4", "2026-02-10T10:00:00Z"])
            hf = base / "hf2026.csv"
            with hf.open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(hdr)
                w.writerow(["z", "Doha", "Hard", "A", "20260201", "aaa", "bbb", "Alcaraz C.", "Munar J.", "6-3 6-3", "2026-02-01T10:00:00Z"])
                w.writerow(["z2", "Rotterdam", "Hard", "A", "20260601", "aaa", "bbb", "Munar J.", "Alcaraz C.", "7-6 6-4", "2026-06-02T12:00:00Z"])

            ten = TennisElo().train_from_dir(base, years=range(2025, 2027), hf_2026_csv=hf)
            self.assertEqual(ten.hf_matches_used, 1)
            self.assertEqual(ten.as_of_date, "20260602")
            self.assertEqual(ten.pid_for_name("Jaume Munar"), 100)
            base_before = ten.base[100]
            self.assertGreater(base_before, 1500)
            # also verify pid_for_name resolves Polymarket full names via by_last_initial
            self.assertEqual(ten.pid_for_name("Carlos Alcaraz"), 200)


class TestClientSafetyGuards(unittest.TestCase):
    def test_session_keygen_pair_valid(self):
        addr, priv = generate_session_keypair()
        self.assertTrue(addr.startswith("0x") and len(addr) == 42)
        self.assertEqual(len(priv.replace("0x", "")), 64)

    def test_rejects_non_deposit_wallet(self):
        fake_client = mock.Mock()
        fake_client.wallet_type = "GNOSIS_SAFE"
        with tempfile.TemporaryDirectory() as td:
            cache_p = Path(td) / "creds.json"
            with mock.patch.dict(os.environ, {
                "PM_SESSION_PRIVATE_KEY": "0x" + "11" * 32,
                "PM_DEPOSIT_WALLET_ADDRESS": "0x" + "22" * 20,
            }), mock.patch("autotrader.polymarket.live_client.CREDS_CACHE_PATH", cache_p), \
                 mock.patch("polymarket.SecureClient.create", return_value=fake_client):
                with self.assertRaises(SessionConfigError):
                    get_session_client()
        fake_client.close.assert_called()

    def test_place_post_only_buy_catches_exception_and_never_retries(self):
        client = mock.Mock()
        client.place_limit_order.side_effect = RuntimeError("balance allowance error")
        cand = {"token_id": "123", "limit_price": 0.45, "shares": 5}
        res = place_post_only_buy(client, cand, 9999999999)
        self.assertFalse(res["ok"])
        self.assertEqual(client.place_limit_order.call_count, 1)
        _, kwargs = client.place_limit_order.call_args
        self.assertTrue(kwargs["post_only"])
        self.assertEqual(kwargs["side"], "BUY")


class TestTransferDestinationGuard(unittest.TestCase):
    def test_allows_owner_derived_and_safe_rejects_stranger(self):
        from unittest import mock
        from autotrader.polymarket import owner_admin as oa
        from autotrader.polymarket.owner_admin import assert_recipient_owned_by_owner
        from polymarket._internal.environment import PRODUCTION_CONFIG
        from polymarket._internal.wallet import derive_beacon_deposit_wallet_address

        owner = "0x1111111111111111111111111111111111111111"
        safe = "0x2222222222222222222222222222222222222222"
        dw = derive_beacon_deposit_wallet_address(owner, PRODUCTION_CONFIG.wallet_derivation)
        with mock.patch.dict("os.environ", {"PM_SAFE_WALLET": safe}):
            assert_recipient_owned_by_owner(dw, owner)
            assert_recipient_owned_by_owner(safe, owner)
        with mock.patch.dict("os.environ", {"PM_SAFE_WALLET": ""}, clear=False):
            assert_recipient_owned_by_owner(dw, owner)
            with self.assertRaises(RuntimeError):
                assert_recipient_owned_by_owner(safe, owner)
        with self.assertRaises(RuntimeError):
            assert_recipient_owned_by_owner("0x3333333333333333333333333333333333333333", owner)

    def test_small_five_dollar_live_bankroll_not_blocked_by_paper_initial_bankroll(self):
        port = build_live_portfolio(5.0, [], [], {}, daily_realized_pnl=0.0, peak_prev=None)
        cand = {"price": 0.05, "shares": 5, "stake": 0.25, "match_key": "m5", "spread": 0.01,
                "liquidity": 50000, "rules_known": True}
        self.assertTrue(evaluate_bet(cand, port, PM_CFG).ok)

    def test_reserved_open_order_usd_counts_unmatched_remainder(self):
        from autotrader.live_pm import reserved_open_order_usd
        orders = [
            {"original_size": 10.0, "size_matched": 4.0, "price": 0.50},
            {"original_size": 5.0, "size_matched": 5.0, "price": 0.80},
        ]
        self.assertAlmostEqual(reserved_open_order_usd(orders), 3.0)

    def test_order_window_counts_respects_day_and_iso_week_ceilings(self):
        import sqlite3
        from datetime import datetime, timezone
        from autotrader.live_pm import order_window_counts
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE live_orders (placed_at TEXT)")
        # now: Wednesday 2026-12-23 12:00 UTC -> day start 00:00, ISO week start Mon 2026-12-21 00:00
        rows = [
            ("2026-12-23T00:00:01.000Z",),  # today
            ("2026-12-23T11:59:59.000Z",),  # today
            ("2026-12-22T23:59:59.999Z",),  # this week (Tue), not today
            ("2026-12-21T00:00:00.000Z",),  # week boundary Monday 00:00
            ("2026-12-20T23:59:59.999Z",),  # Sunday previous week -> excluded from both
        ]
        conn.executemany("INSERT INTO live_orders VALUES (?)", rows)
        d, w = order_window_counts(conn, now_dt=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
        self.assertEqual((d, w), (2, 4))
        conn.close()


class TestDismissHistory(unittest.TestCase):
    def test_dismiss_only_hides_closed_rows_and_preserves_open(self):
        import sqlite3
        from autotrader import storage as st
        from autotrader.live_status import dismiss_history, dismissed_history_ids
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("CREATE TABLE live_orders (id INTEGER PRIMARY KEY, order_id TEXT, status TEXT)")
        conn.executemany("INSERT INTO live_orders (id, order_id, status) VALUES (?,?,?)", [
            (1, "ord_open", "LIVE"),
            (2, "ord_filled", "FILLED"),
            (3, "ord_expired", "CANCELED"),
            (4, "ord_settled", "SETTLED"),
        ])
        # attempting to dismiss LIVE or FILLED rows must be ignored
        dismiss_history(conn, order_ids=["ord_open", "ord_filled", "ord_expired"])
        self.assertEqual(dismissed_history_ids(conn), {"ord_expired"})
        # dismiss_all hides all closed rows, still not open ones
        dismiss_history(conn, dismiss_all=True)
        self.assertEqual(dismissed_history_ids(conn), {"ord_expired", "ord_settled"})
        statuses = {r[0] for r in conn.execute("SELECT status FROM live_orders").fetchall()}
        self.assertEqual(statuses, {"LIVE", "FILLED", "CANCELED", "SETTLED"})
        self.assertTrue(st.kv_get(conn, "pm_dismissed_history_json"))
        conn.close()


class TestBlendedSignalAndRequote(unittest.TestCase):
    def test_group_fair_probs_normalizes_overround(self):
        from autotrader.paper_pm import group_fair_probs
        books = {
            "a": {"best_bid": 0.14, "best_ask": 0.16},   # mid 0.15
            "b": {"best_bid": 0.21, "best_ask": 0.23},   # mid 0.22
            "c": {"best_bid": 0.62, "best_ask": 0.63},   # mid 0.625 -> sum 0.995
        }
        fps = group_fair_probs(books, ["a", "b", "c"])
        self.assertAlmostEqual(sum(fps), 1.0, places=9)
        self.assertAlmostEqual(fps[0], 0.15 / 0.995)
        self.assertIsNone(group_fair_probs({"a": books["a"]}, ["a", "missing"]))

    def test_signal_fields_blends_and_blocks_divergence_and_band(self):
        from autotrader.paper_pm import signal_fields
        cfg = {"market_fair_weight": 0.70, "max_model_market_divergence": 0.20,
               "entry_price_band_min": 0.20, "entry_price_band_max": 0.80}
        # 0.7*0.50 + 0.3*0.58 = 0.524, limit 0.49 -> edge 0.034
        out = signal_fields(0.58, 0.50, 0.49, cfg)
        self.assertAlmostEqual(out["model_prob"], 0.524, places=3)
        self.assertAlmostEqual(out["edge"], 0.034, places=3)
        self.assertIsNone(out["signal_block"])
        # divergence 0.47 - 0.15 = 0.32 > 0.20 -> blocked
        bad = signal_fields(0.47, 0.155, 0.15, cfg)
        self.assertIsNotNone(bad["signal_block"])
        # price outside band
        band = signal_fields(0.30, 0.14, 0.14, cfg)
        self.assertIn("outside entry band", band["signal_block"])

    def test_filled_window_counts_ignores_unfilled_orders(self):
        import sqlite3
        from datetime import datetime, timezone
        from autotrader.live_pm import filled_window_counts
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE live_orders (placed_at TEXT, size_matched REAL)")
        conn.executemany("INSERT INTO live_orders VALUES (?, ?)", [
            ("2026-12-23T01:00:00.000Z", 0.0),
            ("2026-12-23T02:00:00.000Z", 5.0),
            ("2026-12-23T03:00:00.000Z", 2.5),
            ("2026-12-20T02:00:00.000Z", 5.0),
        ])
        d, w = filled_window_counts(conn, now_dt=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
        self.assertEqual((d, w), (2, 2))
        conn.close()

    def test_edge_cancel_removes_low_edge_unfilled_only_and_skips_missing_or_partial(self):
        import sqlite3
        from autotrader.live_pm import cancel_low_edge_bids
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("""CREATE TABLE live_orders (
            id INTEGER PRIMARY KEY, order_id TEXT, token_id TEXT, question TEXT,
            price REAL, shares REAL, size_matched REAL, status TEXT, last_sync_at TEXT, note TEXT, placed_at TEXT)""")
        rows = [
            ("o_low", "t_low", 0.22, 0.0, "LIVE"),        # edge 0.25-0.22=0.03 < 0.04 -> cancel
            ("o_ok", "t_ok", 0.20, 0.0, "LIVE"),          # edge 0.30-0.20=0.10 -> keep
            ("o_blk", "t_blk", 0.40, 0.0, "LIVE"),        # signal_block -> cancel
            ("o_part", "t_part", 0.22, 2.0, "LIVE"),      # partial fill -> never touch
            ("o_absent", "t_absent", 0.50, 0.0, "LIVE"),  # missing fresh candidate -> never cancel blind
        ]
        for i, (oid, tid, px, sm, st) in enumerate(rows, 1):
            conn.execute("INSERT INTO live_orders (id, order_id, token_id, question, price, shares, size_matched, status, placed_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (i, oid, tid, "Q " + tid, px, 5.0, sm, st, "2026-12-25T00:00:00Z"))
        conn.commit()
        pm_cfg = {"min_model_edge": 0.04, "edge_cancel_unfilled_enabled": True, "edge_cancel_max_per_tick": 6}
        cands = [
            {"token_id": "t_low", "model_prob": 0.25, "signal_block": None, "min_edge": 0.04},
            {"token_id": "t_ok", "model_prob": 0.30, "signal_block": None, "min_edge": 0.04},
            {"token_id": "t_blk", "model_prob": 0.60, "signal_block": "divergence", "min_edge": 0.04},
            {"token_id": "t_part", "model_prob": 0.10, "signal_block": None, "min_edge": 0.04},
        ]
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=False), \
             mock.patch("autotrader.live_pm.cancel_orders_safe") as mc, \
             mock.patch("autotrader.live_pm.get_order_safe", return_value={"status": "CANCELED", "size_matched": 0.0}), \
             mock.patch("autotrader.live_pm.storage.log_signal"):
            self.assertEqual(cancel_low_edge_bids(conn, pm_cfg, object(), cands, place=False), 0)
            mc.assert_not_called()
            n = cancel_low_edge_bids(conn, pm_cfg, object(), cands, place=True)
            self.assertEqual(n, 2)
            self.assertEqual({c.args[1][0] for c in mc.call_args_list}, {"o_low", "o_blk"})
        status = {r["order_id"]: (r["status"], r["note"]) for r in conn.execute("SELECT order_id, status, note FROM live_orders").fetchall()}
        self.assertEqual(status["o_low"], ("CANCELED", "EDGE_LOSS"))
        self.assertEqual(status["o_blk"], ("CANCELED", "EDGE_LOSS"))
        self.assertEqual(status["o_ok"][0], "LIVE")
        self.assertEqual(status["o_part"][0], "LIVE")
        self.assertEqual(status["o_absent"][0], "LIVE")
        conn.close()

    def test_requote_cancels_only_outbid_and_respects_cooldown_and_stop(self):
        import sqlite3
        from autotrader import storage as st
        from autotrader.live_pm import requote_live_orders
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("""CREATE TABLE live_orders (
            id INTEGER PRIMARY KEY, order_id TEXT, token_id TEXT, game_start TEXT,
            price REAL, shares REAL, size_matched REAL, status TEXT, last_sync_at TEXT, note TEXT, question TEXT)""")
        fut = "2027-01-01T00:00:00+00:00"
        conn.execute("INSERT INTO live_orders (order_id, token_id, game_start, price, shares, size_matched, status) VALUES (?,?,?,?,?,?,?)",
                     ("o1", "t1", fut, 0.40, 5.0, 0.0, "LIVE"))
        conn.execute("INSERT INTO live_orders (order_id, token_id, game_start, price, shares, size_matched, status) VALUES (?,?,?,?,?,?,?)",
                     ("o2", "t2", fut, 0.40, 5.0, 0.0, "LIVE"))
        conn.commit()
        pm_cfg = {"cancel_unfilled_minutes_before_start": 45, "requote_cooldown_minutes": 10, "requote_max_per_tick": 4}
        books = {"t1": {"best_bid": 0.41, "best_ask": 0.42, "tick": 0.01},
                 "t2": {"best_bid": 0.40, "best_ask": 0.41, "tick": 0.01}}
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=False), \
             mock.patch("autotrader.live_pm.get_books", return_value=books), \
             mock.patch("autotrader.live_pm.cancel_orders_safe", return_value=["o1"]) as mc, \
             mock.patch("autotrader.live_pm.get_order_safe", return_value={"status": "CANCELED", "size_matched": 0.0}), \
             mock.patch("autotrader.live_pm.storage.log_signal"):
            # place=False never cancels
            self.assertEqual(requote_live_orders(conn, pm_cfg, object(), place=False), 0)
            mc.assert_not_called()
            n = requote_live_orders(conn, pm_cfg, object(), place=True)
            self.assertEqual(n, 1)
            mc.assert_called_once_with(mock.ANY, ["o1"])
            r1 = conn.execute("SELECT status, note FROM live_orders WHERE order_id='o1'").fetchone()
            self.assertEqual((r1["status"], r1["note"]), ("CANCELED", "REQUOTE_OUTBID"))
            # o1 now CANCELED so no longer selected; reset o1 to LIVE and verify cooldown blocks immediate requote
            conn.execute("UPDATE live_orders SET status='LIVE' WHERE order_id='o1'")
            conn.commit()
            mc.reset_mock()
            self.assertEqual(requote_live_orders(conn, pm_cfg, object(), place=True), 0)
            mc.assert_not_called()
        conn.close()


class TestSellTakeProfit(unittest.TestCase):
    SELL_CFG = dict(
        PM_CFG,
        live_sell_take_profit_enabled=True, min_exit_edge=0.05, max_exit_spread=0.03,
        min_exit_price=0.05, min_sell_shares=5, live_sell_ttl_minutes=30,
        sell_minutes_to_start_min=10, sell_cooldown_minutes=15,
        sell_max_cancel_per_tick=4, live_max_sells_per_day=20,
        cancel_unfilled_minutes_before_start=45, min_model_edge=0.04,
    )

    def _db(self):
        import sqlite3
        from autotrader import storage as st
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(st.SCHEMA)
        st._migrate_live_schema(conn)
        return conn

    def _buy(self, conn, row_id=1, price=0.24, shares=5.0, size_matched=5.0, status="FILLED", mins_to_kickoff=300):
        from datetime import datetime, timezone, timedelta
        gs = (datetime.now(timezone.utc) + timedelta(minutes=mins_to_kickoff)).isoformat()
        conn.execute(
            "INSERT INTO live_orders (id, order_id, placed_at, league, match_key, market_id, token_id, question, outcome, price, shares, size_matched, stake, model_prob, status, game_start) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row_id, f"buy_{row_id}", "2026-12-25T00:00:00Z", "epl", f"m{row_id}", f"mk{row_id}", f"tok{row_id}", f"Q {row_id}", "Yes", price, shares, size_matched, price * shares, 0.30, status, gs),
        )
        conn.commit()

    def test_partial_sale_proceeds_rollup_settlement_and_idempotency(self):
        from autotrader.live_pm import manage_live_sales, maintain_live
        conn = self._db()
        self._buy(conn, row_id=1, price=0.24, size_matched=5.0, status="FILLED", mins_to_kickoff=-120)
        conn.execute("INSERT INTO live_sales (order_id, buy_row_id, placed_at, token_id, price, shares, size_matched, status) VALUES ('s1',1,'2026-12-25T01:00:00Z','tok1',0.40,5.0,0.0,'LIVE')")
        conn.commit()

        with mock.patch("autotrader.live_pm.get_order_safe", return_value={"status": "CANCELED", "size_matched": 3.0}):
            manage_live_sales(conn, self.SELL_CFG, object(), sess_open={})
        r = conn.execute("SELECT status, size_matched, proceeds FROM live_sales WHERE order_id='s1'").fetchone()
        self.assertEqual((r["status"], r["size_matched"], round(r["proceeds"], 4)), ("CANCELED", 3.0, 1.2))
        b = conn.execute("SELECT status, sold_shares, sale_proceeds FROM live_orders WHERE id=1").fetchone()
        self.assertEqual((b["status"], round(b["sold_shares"], 4), round(b["sale_proceeds"], 4)), ("FILLED", 3.0, 1.2))

        # run twice more -> aggregates must never double count
        manage_live_sales(conn, self.SELL_CFG, object(), sess_open={})
        b2 = conn.execute("SELECT sold_shares, sale_proceeds FROM live_orders WHERE id=1").fetchone()
        self.assertAlmostEqual(b2["sold_shares"], 3.0)
        self.assertAlmostEqual(b2["sale_proceeds"], 1.2)

        # settlement of remaining 2 shares at 1.0: proceeds 1.20 + 2*1.0 - cost 5*0.24 (1.20) = +2.00
        gm = {"closed": True, "outcomePrices": '["1","0"]', "outcomes": '["Yes","No"]'}
        with mock.patch("autotrader.live_pm.fetch_session_open_orders", return_value=[]), \
             mock.patch("autotrader.live_pm.get_market_by_id", return_value=gm), \
             mock.patch("autotrader.live_pm.get_books", return_value={"tok1": {"best_bid": 0.95, "best_ask": 0.97}}), \
             mock.patch("autotrader.live_pm.stop_file_exists", return_value=False):
            maintain_live(conn, {"polymarket": self.SELL_CFG}, object())
        s = conn.execute("SELECT status, pnl FROM live_orders WHERE id=1").fetchone()
        self.assertEqual(s["status"], "SETTLED")
        self.assertAlmostEqual(s["pnl"], 2.0, places=6)
        conn.close()

    def test_fully_sold_position_books_sold_exit_and_frees_slot(self):
        from autotrader.live_pm import manage_live_sales
        conn = self._db()
        self._buy(conn, row_id=1, price=0.25, size_matched=5.0, status="FILLED")
        conn.execute("INSERT INTO live_sales (order_id, buy_row_id, placed_at, token_id, price, shares, size_matched, status) VALUES ('s1',1,'2026-12-25T01:00:00Z','tok1',0.40,5.0,3.0,'LIVE')")
        conn.commit()

        # partial fill first: still open, not exited yet
        manage_live_sales(conn, self.SELL_CFG, object(), sess_open={"s1": {"status": "LIVE", "size_matched": 3.0}})
        self.assertEqual(conn.execute("SELECT status FROM live_orders WHERE id=1").fetchone()["status"], "FILLED")

        # final 2 shares match -> whole 5-share position exited, booked immediately
        manage_live_sales(conn, self.SELL_CFG, object(), sess_open={"s1": {"status": "MATCHED", "size_matched": 5.0}})
        b = conn.execute("SELECT status, note, pnl, settle_price, sold_shares, sale_proceeds FROM live_orders WHERE id=1").fetchone()
        self.assertEqual((b["status"], b["note"]), ("SETTLED", "SOLD_EXIT"))
        self.assertAlmostEqual(b["pnl"], 0.75, places=6)
        self.assertAlmostEqual(b["sale_proceeds"], 2.0, places=6)
        self.assertAlmostEqual(b["sold_shares"], 5.0, places=6)
        open_tokens = [r[0] for r in conn.execute("SELECT token_id FROM live_orders WHERE status IN ('LIVE','FILLED')").fetchall()]
        self.assertEqual(open_tokens, [])
        conn.close()

    def test_place_exit_sells_spread_ev_band_and_safety_gates(self):
        from autotrader.live_pm import place_exit_sells
        conn = self._db()
        self._buy(conn, row_id=1, mins_to_kickoff=300)   # good EV + tight spread (despite entry signal_block)
        self._buy(conn, row_id=2, mins_to_kickoff=300)   # wide spread -> skip
        self._buy(conn, row_id=3, mins_to_kickoff=300)   # low EV -> skip
        self._buy(conn, row_id=4, mins_to_kickoff=5)     # too close to kickoff -> skip
        self._buy(conn, row_id=5, mins_to_kickoff=300)   # missing candidate -> skip blind
        self._buy(conn, row_id=6, mins_to_kickoff=300)   # already open SELL on position -> skip
        conn.execute("INSERT INTO live_sales (order_id, buy_row_id, placed_at, token_id, price, shares, size_matched, status) VALUES ('open_s',6,'2026-12-25T01:00:00Z','tok6',0.50,5.0,0.0,'LIVE')")
        conn.commit()

        cands = [
            {"token_id": "tok1", "model_prob": 0.34, "tick": 0.01, "signal_block": "price outside entry band"},
            {"token_id": "tok2", "model_prob": 0.30, "tick": 0.01, "signal_block": None},
            {"token_id": "tok3", "model_prob": 0.38, "tick": 0.01, "signal_block": None},
            {"token_id": "tok4", "model_prob": 0.30, "tick": 0.01, "signal_block": None},
            {"token_id": "tok6", "model_prob": 0.20, "tick": 0.01, "signal_block": None},
        ]
        books = {
            "tok1": {"best_bid": 0.40, "best_ask": 0.42, "tick": 0.01},
            "tok2": {"best_bid": 0.40, "best_ask": 0.45, "tick": 0.01},
            "tok3": {"best_bid": 0.40, "best_ask": 0.42, "tick": 0.01},
            "tok4": {"best_bid": 0.40, "best_ask": 0.42, "tick": 0.01},
            "tok5": {"best_bid": 0.60, "best_ask": 0.61, "tick": 0.01},
            "tok6": {"best_bid": 0.40, "best_ask": 0.42, "tick": 0.01},
        }
        client = mock.Mock()
        client.place_limit_order.return_value = mock.Mock(ok=True, order_id="sell_1", status="LIVE")
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=False), \
             mock.patch("autotrader.live_pm.get_books", return_value=books):
            self.assertEqual(place_exit_sells(conn, self.SELL_CFG, client, cands, place=False), 0)
            client.place_limit_order.assert_not_called()
            n = place_exit_sells(conn, self.SELL_CFG, client, cands, place=True)
            self.assertEqual(n, 1)
        _, kw = client.place_limit_order.call_args
        self.assertEqual((kw["side"], kw["post_only"], kw["asset_id"], kw["price"], kw["size"]), ("SELL", True, "tok1", "0.41", "5"))
        rows = conn.execute("SELECT buy_row_id, price, shares FROM live_sales WHERE order_id='sell_1'").fetchall()
        self.assertEqual([(r["buy_row_id"], r["price"], r["shares"]) for r in rows], [(1, 0.41, 5.0)])

        # STOP file blocks SELL placement too
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=True):
            self.assertEqual(place_exit_sells(conn, self.SELL_CFG, client, cands, place=True), 0)
        conn.close()

    def test_cancel_stale_exit_sells_undercut_and_spread_with_cooldown(self):
        from autotrader.live_pm import cancel_stale_exit_sells
        conn = self._db()
        self._buy(conn, row_id=1)
        conn.execute("INSERT INTO live_sales (order_id, buy_row_id, placed_at, token_id, price, shares, size_matched, status) VALUES ('s1',1,'2026-12-25T01:00:00Z','tok1',0.41,5.0,0.0,'LIVE')")
        conn.commit()
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=False), \
             mock.patch("autotrader.live_pm.cancel_orders_safe", return_value=["s1"]), \
             mock.patch("autotrader.live_pm.get_order_safe", return_value={"status": "CANCELED", "size_matched": 1.0}), \
             mock.patch("autotrader.live_pm.get_books", return_value={"tok1": {"best_bid": 0.39, "best_ask": 0.40, "tick": 0.01}}):
            self.assertEqual(cancel_stale_exit_sells(conn, self.SELL_CFG, object(), place=True), 1)
        s = conn.execute("SELECT status, size_matched, proceeds FROM live_sales WHERE order_id='s1'").fetchone()
        # partial fill of 1 share before cancel must be preserved and rolled into sale proceeds
        self.assertEqual((s["status"], s["size_matched"], round(s["proceeds"], 4)), ("CANCELED", 1.0, 0.41))
        b = conn.execute("SELECT sold_shares, sale_proceeds, status FROM live_orders WHERE id=1").fetchone()
        self.assertEqual((b["sold_shares"], round(b["sale_proceeds"], 4), b["status"]), (1.0, 0.41, "FILLED"))
        conn.close()

    def test_open_sell_orders_excluded_from_buy_exposure_and_reservations(self):
        from autotrader.live_pm import build_live_portfolio, reserved_open_order_usd
        orders = [
            {"asset_id": "t3", "side": "BUY", "condition_id": "c3", "original_size": 10.0, "size_matched": 4.0, "price": 0.50},
            {"asset_id": "t1", "side": "SELL", "condition_id": "c1", "original_size": 5.0, "size_matched": 0.0, "price": 0.60},
        ]
        positions = [{"token_id": "t1", "condition_id": "c1", "current_size": 5.0, "total_cost_usdc": 2.0,
                      "current_value": 2.4, "redeemable": False, "status": "OPEN"}]
        self.assertAlmostEqual(reserved_open_order_usd(orders), 3.0)
        port = build_live_portfolio(60.0, positions, orders, {}, daily_realized_pnl=0.0, peak_prev=60.0)
        self.assertAlmostEqual(port["open_exposure_total"], 5.0)
        self.assertEqual(port["live_open_orders"], 1)
        self.assertEqual(port["open_count"], 2)

    def test_place_post_only_sell_client_no_retry_on_error(self):
        from autotrader.polymarket.live_client import place_post_only_sell
        client = mock.Mock()
        client.place_limit_order.side_effect = RuntimeError("not enough balance / allowance")
        res = place_post_only_sell(client, "123", 0.41, 5, 9999999999)
        self.assertFalse(res["ok"])
        self.assertEqual(client.place_limit_order.call_count, 1)
        _, kw = client.place_limit_order.call_args
        self.assertEqual((kw["side"], kw["post_only"]), ("SELL", True))


class TestLiveStallSafeguards(unittest.TestCase):
    def _mem_conn(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(storage.SCHEMA)
        return conn

    def test_save_port_cache_never_overwrites_good_cache_with_error(self):
        import json
        from autotrader.live_status import save_port_cache
        conn = self._mem_conn()
        save_port_cache({"equity": 25.0, "cash_usd": 20.3, "open_exposure_total": 4.7}, conn)
        good = storage.kv_get(conn, "pm_live_port_cache_json")
        save_port_cache({"error": "timeout"}, conn)
        save_port_cache({"equity": None}, conn)
        self.assertEqual(storage.kv_get(conn, "pm_live_port_cache_json"), good)
        self.assertEqual(json.loads(good)["equity"], 25.0)
        conn.close()

    def test_error_port_preserves_last_known_equity(self):
        from autotrader.live_pm import _error_port
        from autotrader.live_status import save_port_cache
        conn = self._mem_conn()
        save_port_cache({"equity": 25.0, "cash_usd": 20.3, "open_exposure_total": 4.7}, conn)
        p = _error_port(conn, "boom")
        self.assertEqual(p["equity"], 25.0)
        self.assertEqual(p["open_exposure_total"], 4.7)
        self.assertIn("boom", p["error"])
        self.assertEqual(p["open_count"], 999)
        conn.close()

    def test_maintain_live_skips_while_another_process_holds_lock(self):
        import fcntl
        import tempfile
        from autotrader import live_pm
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "paper.sqlite"
            import sqlite3
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            conn.executescript(storage.SCHEMA)
            lock_file = Path(str(db_path)).with_suffix(".maintain.lock")
            with open(lock_file, "w") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                with mock.patch.object(live_pm, "stop_file_exists", return_value=False), \
                     mock.patch.object(live_pm, "_maintain_live_impl") as impl:
                    live_pm.maintain_live(conn, {"polymarket": {}}, object())
                    impl.assert_not_called()
            conn.close()

    def test_get_books_fallback_uses_bounded_parallel_http(self):
        import json
        from autotrader.polymarket import client as pm_client

        class FakeResp:
            headers = {}
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read1(self, n=-1):
                if self.done:
                    return b""
                self.done = True
                return json.dumps({"asset_id": "t1", "bids": [{"price": "0.11"}], "asks": [{"price": "0.12"}], "tick_size": "0.01"}).encode()

        fake_http_bytes = mock.Mock(side_effect=lambda url, timeout=25, retries=2: json.dumps({
            "asset_id": url.split("token_id=")[-1], "bids": [{"price": "0.11"}], "asks": [{"price": "0.12"}], "tick_size": "0.01"
        }).encode())
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("batch books down")), \
             mock.patch("autotrader.util.http_bytes", fake_http_bytes):
            books = pm_client.get_books(["a", "b", "c"])
        self.assertEqual(set(books.keys()), {"a", "b", "c"})
        self.assertEqual(books["a"]["best_bid"], 0.11)
        for c in fake_http_bytes.call_args_list:
            self.assertEqual(c.kwargs, {"timeout": 5, "retries": 0})
