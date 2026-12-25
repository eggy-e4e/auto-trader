import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from autotrader import pm_external
from autotrader.live_pm import cancel_low_edge_bids

FUTURE_DATE = "01/01/2099"
FUTURE_TIME = "20:00"
FUTURE_ISO = "2099-01-01T20:00:00+00:00"


def _csv_text(rows):
    header = "Div,Date,Time,HomeTeam,AwayTeam,B365H,B365D,B365A,AvgH,AvgD,AvgA"
    lines = [header]
    for r in rows:
        lines.append(",".join(str(x) for x in r))
    return "\n".join(lines) + "\n"


class TestExternalOddsParsing(unittest.TestCase):
    def test_novig_conservative_min_of_avg_and_b365(self):
        text = _csv_text([
            ("E0", FUTURE_DATE, FUTURE_TIME, "Arsenal", "Bournemouth", 1.90, 3.60, 4.20, 1.95, 3.55, 4.10),
        ])
        by_div = pm_external.parse_fixtures_odds(text)
        row = by_div["E0"][0]
        ih, id_, ia = 1 / 1.90, 1 / 3.60, 1 / 4.20
        s1 = ih + id_ + ia
        bh, bd, ba = ih / s1, id_ / s1, ia / s1
        ah, ad, aa = 1 / 1.95, 1 / 3.55, 1 / 4.10
        s2 = ah + ad + aa
        self.assertAlmostEqual(row["fair"]["home"], min(bh, ah / s2), places=6)
        self.assertAlmostEqual(row["fair"]["draw"], min(bd, ad / s2), places=6)
        self.assertAlmostEqual(row["fair"]["away"], min(ba, aa / s2), places=6)
        self.assertAlmostEqual(sum(row["fair"].values()), 1.0, delta=0.02)

    def test_invalid_overround_and_short_odds_rejected(self):
        text = _csv_text([
            ("E0", FUTURE_DATE, FUTURE_TIME, "TeamA", "TeamB", 1.01, 3.0, 4.0, 1.01, 3.0, 4.0),
            ("E0", FUTURE_DATE, FUTURE_TIME, "TeamC", "TeamD", 1.10, 2.0, 3.0, 1.10, 2.0, 3.0),
        ])
        self.assertEqual(pm_external.parse_fixtures_odds(text), {})

    def test_cache_refresh_fallback_and_staleness(self):
        text = _csv_text([
            ("E1", FUTURE_DATE, FUTURE_TIME, "QPR", "WBA", 2.50, 3.20, 2.80, 2.45, 3.25, 2.85),
        ])
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "fixtures.csv"
            calls = []

            def ok_fetch(u):
                calls.append(u)
                return text

            by1, m1 = pm_external.load_external_odds(cache_path=cp, fetcher=ok_fetch, now_ts=1_000_000.0)
            self.assertFalse(m1["stale"])
            self.assertFalse(m1["from_cache"])
            self.assertEqual(len(calls), 1)

            def boom(u):
                raise RuntimeError("offline")

            by2, m2 = pm_external.load_external_odds(cache_path=cp, fetcher=boom, now_ts=1_000_000.0 + 3600)
            self.assertEqual(len(calls), 1)
            self.assertTrue(m2["from_cache"])
            self.assertFalse(m2["stale"])
            self.assertIn("QPR", str(by2))

            by3, m3 = pm_external.load_external_odds(cache_path=cp, fetcher=boom, now_ts=1_000_000.0 + 7 * 3600)
            self.assertFalse(m3["stale"])
            self.assertIsNotNone(pm_external.find_external_fixture(by3, "E1", "Queens Park Rangers", "West Bromwich Albion", FUTURE_ISO))

            _, m4 = pm_external.load_external_odds(cache_path=cp, fetcher=boom, now_ts=1_000_000.0 + 25 * 3600)
            self.assertTrue(m4["stale"])

    def test_html_response_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "fixtures.csv"
            _, meta = pm_external.load_external_odds(cache_path=cp, fetcher=lambda u: "<html><body>blocked</body></html>", now_ts=1000.0)
            self.assertTrue(meta["stale"])
            self.assertIsNotNone(meta["error"])


class TestExternalCandidates(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "min_shares": 5,
            "max_stake_usd": 4.0,
            "max_spread": 0.03,
            "min_minutes_to_start_for_entry": 60,
            "soccer_series": {"epl": "10188"},
            "external_series_div": {"epl": "E0"},
            "external_min_edge": 0.02,
            "external_cancel_min_edge": 0.01,
            "external_stake_usd": 2.0,
            "external_price_band_min": 0.08,
            "external_price_band_max": 0.80,
        }
        self.text = _csv_text([
            ("E0", FUTURE_DATE, FUTURE_TIME, "Arsenal", "Bournemouth", 1.50, 4.50, 7.00, 1.48, 4.60, 7.20),
        ])
        self.ms = [
            {"condition_id": "c_home", "market_id": "m1", "question": "Will Arsenal win on 2099-01-01?",
             "token_ids": ["t_home"], "tick": 0.01, "min_shares": 5, "game_start": FUTURE_ISO,
             "match_key": "arsenal-vs-bournemouth", "event_title": "Arsenal vs. Bournemouth", "event_id": "e1"},
            {"condition_id": "c_draw", "market_id": "m2", "question": "Will Arsenal vs. Bournemouth end in a draw?",
             "token_ids": ["t_draw"], "tick": 0.01, "min_shares": 5, "game_start": FUTURE_ISO,
             "match_key": "arsenal-vs-bournemouth", "event_title": "Arsenal vs. Bournemouth", "event_id": "e1"},
            {"condition_id": "c_away", "market_id": "m3", "question": "Will Bournemouth win on 2099-01-01?",
             "token_ids": ["t_away"], "tick": 0.01, "min_shares": 5, "game_start": FUTURE_ISO,
             "match_key": "arsenal-vs-bournemouth", "event_title": "Arsenal vs. Bournemouth", "event_id": "e1"},
        ]

    def _run(self, books, meta_override=None):
        meta = {"stale": False, "age_hours": 1.0}
        if meta_override:
            meta.update(meta_override)
        by_div = pm_external.parse_fixtures_odds(self.text)

        with mock.patch("autotrader.pm_external.fetch_series_moneylines", return_value=self.ms), \
                mock.patch("autotrader.pm_external.get_books", return_value=books), \
                mock.patch("autotrader.pm_external.datetime") as md:
            now = datetime(2099, 1, 1, 12, 0, tzinfo=timezone.utc)
            md.now.return_value = now
            md.strptime.side_effect = datetime.strptime
            cands, skips, _ = pm_external.build_external_fair_candidates(None, self.cfg, odds_loader=lambda: (by_div, meta))
        return {c["outcome"] if c["outcome"] != "Yes" else c["question"]: c for c in cands}, cands, skips

    def test_builds_candidates_with_sharp_fair_and_target_stake(self):
        books = {
            "t_home": {"best_bid": 0.62, "best_ask": 0.63, "spread": 0.01},
            "t_draw": {"best_bid": 0.23, "best_ask": 0.24, "spread": 0.01},
            "t_away": {"best_bid": 0.13, "best_ask": 0.14, "spread": 0.01},
        }
        by_q, cands, _ = self._run(books)
        self.assertEqual(len(cands), 3)
        self.assertEqual(len({c["match_key"] for c in cands}), 1)
        away = [c for c in cands if "Bournemouth win" in c["question"]][0]
        self.assertIsNone(away["signal_block"])
        self.assertGreater(away["model_prob"], 0.10)
        self.assertAlmostEqual(away["stake"], round(away["shares"] * away["price"], 4), places=4)
        self.assertLessEqual(away["stake"], 4.0 + 1e-9)
        self.assertGreaterEqual(away["shares"], 5)
        self.assertEqual(away["min_edge"], 0.02)
        self.assertEqual(away["cancel_min_edge"], 0.01)

    def test_stale_meta_blocks_all(self):
        books = {
            "t_home": {"best_bid": 0.62, "best_ask": 0.63, "spread": 0.01},
            "t_draw": {"best_bid": 0.23, "best_ask": 0.24, "spread": 0.01},
            "t_away": {"best_bid": 0.13, "best_ask": 0.14, "spread": 0.01},
        }
        _, cands, _ = self._run(books, meta_override={"stale": True})
        self.assertTrue(cands)
        self.assertTrue(all(c["signal_block"] for c in cands))

    def test_missing_fixture_blocks_all(self):
        with mock.patch("autotrader.pm_external.fetch_series_moneylines", return_value=self.ms), \
                mock.patch("autotrader.pm_external.get_books", return_value={
                    "t_home": {"best_bid": 0.62, "best_ask": 0.63, "spread": 0.01},
                    "t_draw": {"best_bid": 0.23, "best_ask": 0.24, "spread": 0.01},
                    "t_away": {"best_bid": 0.13, "best_ask": 0.14, "spread": 0.01},
                }), \
                mock.patch("autotrader.pm_external.datetime") as md:
            md.now.return_value = datetime(2099, 1, 1, 12, 0, tzinfo=timezone.utc)
            cands, _, _ = pm_external.build_external_fair_candidates(
                None, self.cfg, odds_loader=lambda: ({}, {"stale": False})
            )
        self.assertTrue(cands)
        self.assertTrue(all(c["signal_block"] == "no external bookmaker odds for fixture" for c in cands))

    def test_wide_spread_and_out_of_band_blocked(self):
        books = {
            "t_home": {"best_bid": 0.62, "best_ask": 0.67, "spread": 0.05},
            "t_draw": {"best_bid": 0.82, "best_ask": 0.83, "spread": 0.01},
            "t_away": {"best_bid": 0.13, "best_ask": 0.14, "spread": 0.01},
        }
        _, cands, _ = self._run(books)
        home = [c for c in cands if "Arsenal win" in c["question"]][0]
        draw = [c for c in cands if "end in a draw" in c["question"]][0]
        self.assertIn("spread", home["signal_block"])
        self.assertIn("outside external entry band", draw["signal_block"])


class TestCancelHysteresis(unittest.TestCase):
    def test_cancel_min_edge_hysteresis(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("""CREATE TABLE live_orders (
            id INTEGER PRIMARY KEY, order_id TEXT, token_id TEXT, question TEXT,
            price REAL, shares REAL, size_matched REAL, status TEXT, last_sync_at TEXT, note TEXT, placed_at TEXT)""")
        rows = [
            ("o_keep", "t_keep", 0.20),   # model 0.212 -> edge 0.012 >= cancel 0.01, < entry 0.02 -> KEEP
            ("o_drop", "t_drop", 0.20),   # model 0.204 -> edge 0.004 < cancel 0.01 -> CANCEL
        ]
        for i, (oid, tid, px) in enumerate(rows, 1):
            conn.execute("INSERT INTO live_orders (id, order_id, token_id, question, price, shares, size_matched, status, placed_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (i, oid, tid, "Q " + tid, px, 10.0, 0.0, "LIVE", "2026-12-25T00:00:00Z"))
        conn.commit()
        pm_cfg = {"min_model_edge": 0.02, "edge_cancel_unfilled_enabled": True, "edge_cancel_max_per_tick": 6}
        cands = [
            {"token_id": "t_keep", "model_prob": 0.212, "signal_block": None, "min_edge": 0.02, "cancel_min_edge": 0.01},
            {"token_id": "t_drop", "model_prob": 0.204, "signal_block": None, "min_edge": 0.02, "cancel_min_edge": 0.01},
        ]
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=False), \
                mock.patch("autotrader.live_pm.cancel_orders_safe") as mc, \
                mock.patch("autotrader.live_pm.get_order_safe", return_value={"status": "CANCELED", "size_matched": 0.0}), \
                mock.patch("autotrader.live_pm.storage.log_signal"):
            n = cancel_low_edge_bids(conn, pm_cfg, object(), cands, place=True)
            self.assertEqual(n, 1)
            self.assertEqual(mc.call_args_list[0].args[1][0], "o_drop")
        status = {r["order_id"]: r["status"] for r in conn.execute("SELECT order_id, status FROM live_orders").fetchall()}
        self.assertEqual(status, {"o_keep": "LIVE", "o_drop": "CANCELED"})
        conn.close()


if __name__ == "__main__":
    unittest.main()


class TestExternalTakeProfitScalp(unittest.TestCase):
    def _run_exit(self, sell_bid, sell_ask, entry=0.11, fair=0.136, external=True):
        from autotrader import live_pm
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        from autotrader import storage as st
        conn.executescript(st.SCHEMA)
        st._migrate_live_schema(conn)
        gs = (datetime.now(timezone.utc) + timedelta(minutes=300)).isoformat()
        conn.execute(
            "INSERT INTO live_orders (id, order_id, placed_at, league, match_key, market_id, token_id, question, outcome, price, shares, size_matched, stake, model_prob, status, game_start) VALUES (1,'b1','2026-12-25T00:00:00Z','epl','m1','mk1','tok1','CP win','Yes',?,?,?,?,?,'FILLED',?)",
            (entry, 9.0, 9.0, round(entry * 9, 4), fair, gs),
        )
        conn.commit()
        cfg = {
            "live_strategy": "external_sharp_fair" if external else "poisson",
            "live_sell_take_profit_enabled": True,
            "min_exit_edge": 0.05, "max_exit_spread": 0.03, "min_exit_price": 0.05,
            "min_sell_shares": 5, "live_sell_ttl_minutes": 30, "sell_minutes_to_start_min": 10,
            "sell_cooldown_minutes": 15, "live_max_sells_per_day": 20,
            "external_tp_pct": 0.30, "external_tp_min_profit_per_share": 0.03,
        }
        client = mock.Mock()
        client.place_limit_order.return_value = mock.Mock(ok=True, order_id="s1", status="LIVE")
        cands = [{"token_id": "tok1", "model_prob": fair, "tick": 0.01}]
        books = {"tok1": {"best_bid": sell_bid, "best_ask": sell_ask, "tick": 0.01}}
        with mock.patch("autotrader.live_pm.stop_file_exists", return_value=False), \
                mock.patch("autotrader.live_pm.get_books", return_value=books):
            n = live_pm.place_exit_sells(conn, cfg, client, cands, place=True)
        conn.close()
        return n

    def test_external_tp_scalps_convergence_below_fair_plus_5c(self):
        # fair 0.136 -> old rule required sell >= 0.186; entry 0.11 -> TP target = max(0.14, min(0.136, 0.143)) = 0.14
        self.assertEqual(self._run_exit(0.13, 0.15, external=True), 1)   # joins ask at 0.14 >= 0.14
        self.assertEqual(self._run_exit(0.12, 0.14, external=True), 0)   # sell_price 0.13 < 0.14 target

    def test_external_tp_also_fires_on_overpricing_spike(self):
        # sell_price 0.19 - fair 0.136 = 0.054 >= 0.05 -> EV branch fires even above fair
        self.assertEqual(self._run_exit(0.18, 0.20, external=True), 1)

    def test_legacy_strategy_keeps_strict_ev_exit_gate(self):
        self.assertEqual(self._run_exit(0.13, 0.15, external=False), 0)
        self.assertEqual(self._run_exit(0.18, 0.20, external=False), 1)
