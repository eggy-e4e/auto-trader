import sqlite3
import unittest
from unittest import mock

from autotrader import storage, venue_paper
from autotrader.venues import assert_paper_only, get_venue, normalize_candles
from autotrader.venues.aster import AsterAdapter
from autotrader.venues.dydx import DydxAdapter
from autotrader.venues.lighter import LighterAdapter

NOW_MS = 1_800_000_000_000


def _rising_candles(n=140, base=100.0):
    span = 15 * 60_000
    start = NOW_MS - n * span
    t, o, h, l, c, v = [], [], [], [], [], []
    for i in range(n):
        px = base + i * 0.25
        t.append(start + i * span)
        o.append(px - 0.1)
        h.append(px + 0.2)
        l.append(px - 0.2)
        c.append(px)
        v.append(10.0)
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "close_t": [x + span for x in t]}


class FakeAdapter:
    venue_id = "fake"
    display_name = "Fake"
    default_coins = lambda self: ["BTC"]

    def __init__(self, mids=None, tf=None):
        self._mids = mids or {"BTC": 120.0}
        self._tf = tf or _rising_candles()

    def default_coins(self):
        return ["BTC"]

    def mids(self):
        return dict(self._mids)

    def candles(self, coin, tf_min, limit=300):
        return self._tf


class TestAdaptersOffline(unittest.TestCase):
    def test_normalize_candles_closed_only_sorted_dedup_limit(self):
        span = 15 * 60_000
        t0 = NOW_MS - 10 * span
        rows = [
            (t0 + 2 * span, 3, 4, 2, 3.5, 10),
            (t0, 1, 2, 0.5, 1.5, 5),
            (t0 + 1 * span, 2, 3, 1, 2.5, 7),
            (t0 + 1 * span, 2, 3, 1, 2.6, 8),
            (NOW_MS - 60_000, 9, 10, 9, 9.5, 1),  # still forming
        ]
        out = normalize_candles(rows, 15, now_ms=NOW_MS, limit=2)
        self.assertEqual(len(out["c"]), 2)
        self.assertEqual(out["c"], [2.6, 3.5])
        self.assertEqual(out["t"], sorted(out["t"]))
        for t in out["t"]:
            self.assertLessEqual(t + span, NOW_MS)

    def test_dydx_symbol_filter_and_iso_candles(self):
        a = DydxAdapter()
        markets = {
            "markets": {
                "BTC-USD": {"ticker": "BTC-USD", "status": "ACTIVE", "oraclePrice": "50000.5"},
                "SUI-USD": {"ticker": "SUI-USD", "status": "FINAL_SETTLEMENT", "oraclePrice": "1.5"},
            }
        }
        span = 15 * 60_000
        t0 = NOW_MS - 10 * span
        t1 = t0 + span
        iso = lambda ms: __import__("datetime").datetime.fromtimestamp(ms / 1000, tz=__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        candle_payload = {
            "candles": [
                {"startedAt": iso(t1), "open": "101", "high": "103", "low": "100", "close": "102", "baseTokenVolume": "5"},
                {"startedAt": iso(t0), "open": "100", "high": "102", "low": "99", "close": "101", "baseTokenVolume": "3"},
            ]
        }
        with mock.patch.object(a, "_get_json", side_effect=lambda path, params=None: markets if "perpetualMarkets" == path.split("/")[-1] and params is None else candle_payload):
            with mock.patch("autotrader.venues.base.time.time", return_value=NOW_MS / 1000):
                self.assertEqual(a.symbol_for("BTC"), "BTC-USD")
                self.assertEqual(a.symbol_for("SUI"), "SUI-USD")  # fallback string, not in ACTIVE map
                self.assertNotIn("SUI", a.markets_map())
                tf = a.candles("BTC", 15, limit=10)
                self.assertEqual(tf["c"], [101.0, 102.0])
                mids = a.mids()
                self.assertEqual(mids, {"BTC": 50000.5})

    def test_aster_usdt_perp_filter_and_klines(self):
        a = AsterAdapter()
        ex = {
            "symbols": [
                {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"},
                {"symbol": "BTCUSDC", "baseAsset": "BTC", "quoteAsset": "USDC", "contractType": "PERPETUAL", "status": "TRADING"},
                {"symbol": "BTCUSD1", "baseAsset": "BTC", "quoteAsset": "USD1", "contractType": "PERPETUAL", "status": "TRADING"},
            ]
        }
        span = 15 * 60_000
        t0 = NOW_MS - 5 * span
        kl = [[t0 + i * span, str(100 + i), str(101 + i), str(99 + i), str(100.5 + i), "12"] for i in range(3)]
        with mock.patch.object(a, "_get_json", side_effect=lambda path, params=None: ex if "exchangeInfo" in path else kl):
            with mock.patch("autotrader.venues.base.time.time", return_value=NOW_MS / 1000):
                self.assertEqual(a.symbol_for("BTC"), "BTCUSDT")
                tf = a.candles("BTC", 15, limit=10)
                self.assertEqual(tf["c"], [100.5, 101.5, 102.5])

    def test_lighter_market_id_dynamic_and_candles(self):
        a = LighterAdapter()
        ob = {
            "order_books": [
                {"symbol": "BTC", "market_id": 1, "market_type": "perp", "status": "active"},
                {"symbol": "ETH", "market_id": 0, "market_type": "perp", "status": "active"},
                {"symbol": "XAUT/USDC", "market_id": 99, "market_type": "spot", "status": "active"},
            ]
        }
        cd = {"code": 200, "r": "15m", "c": [
            {"t": NOW_MS - 2 * 900_000, "o": 10, "h": 11, "l": 9, "c": 10.5},
            {"t": NOW_MS - 1 * 900_000, "o": 10.5, "h": 12, "l": 10, "c": 11.5, "v": 2.0},
        ]}

        def fake_get(path, params=None):
            if path == "/api/v1/orderBooks":
                return ob
            if path == "/api/v1/candles":
                self.assertEqual(params["market_id"], 1)
                self.assertIn("start_timestamp", params)
                self.assertIn("end_timestamp", params)
                self.assertIn("count_back", params)
                return cd
            raise AssertionError(path)

        with mock.patch.object(a, "_get_json", side_effect=fake_get):
            with mock.patch("autotrader.venues.lighter.time.time", return_value=NOW_MS / 1000):
                self.assertEqual(a.market_id_for("ETH"), 0)
                with self.assertRaises(KeyError):
                    a.market_id_for("NOPE")
                tf = a.candles("BTC", 15, limit=10)
                self.assertEqual(tf["c"], [10.5, 11.5])
                self.assertEqual(tf["v"], [0.0, 2.0])


class TestVenuePaperEngine(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(storage.SCHEMA)
        venue_paper.ensure_tables(self.conn)
        self.full_cfg = {
            "perp_venues": {
                "dydx": {
                    "enabled": True, "execution_mode": "paper", "virtual_capital_usd": 1000.0,
                    "leverage": 5.0, "risk_usd": 1.5, "max_margin_per_position_usd": 30.0,
                    "max_positions": 2, "min_order_notional_usd": 10.0,
                    "stop": {"mode": "fixed", "bps": 150}, "tp_rr": 2.0, "exit_flip": False,
                    "direction": "both", "taker_fee_bps": 5.0, "maker_fee_bps": 2.0, "slip_bps": 2.0,
                    "cooldown_min": 20, "coins": ["BTC"],
                    "signal": {"kind": "ema_state", "tf_min": 15, "params": {"fast": 3, "slow": 8}},
                }
            }
        }

    def tearDown(self):
        self.conn.close()

    def test_paper_only_guard_everywhere(self):
        bad = {"perp_venues": {"dydx": {"execution_mode": "live"}}}
        with self.assertRaises(PermissionError):
            venue_paper.tick_venue_paper(self.conn, "dydx", bad, adapter=FakeAdapter())
        with self.assertRaises(PermissionError):
            venue_paper.build_venue_snapshot(self.conn, "dydx", bad, adapter=FakeAdapter())
        with self.assertRaises(PermissionError):
            assert_paper_only({"execution_mode": "testnet-live"})

    def test_open_sltp_and_take_profit_zero_slip(self):
        ad = FakeAdapter(mids={"BTC": 100.0})
        with mock.patch("autotrader.venue_paper.time.time", return_value=NOW_MS / 1000):
            r1 = venue_paper.tick_venue_paper(self.conn, "dydx", self.full_cfg, adapter=ad, now_ms=NOW_MS)
            self.assertEqual(r1["opened"], 1)
            row = self.conn.execute("SELECT * FROM venue_paper_positions WHERE venue='dydx'").fetchone()
            self.assertEqual(row["side"], "BUY")
            entry = row["entry_price"]
            self.assertAlmostEqual(entry, 100.0 * 1.0002, places=4)
            self.assertAlmostEqual(row["tp_price"] / entry - 1.0, 0.03, places=5)

            snap = venue_paper.build_venue_snapshot(self.conn, "dydx", self.full_cfg, adapter=ad)
            self.assertEqual(snap["open_count"], 1)
            self.assertLess(snap["unrealized_pnl"], 0)  # adverse entry slippage marked against entry
            self.assertAlmostEqual(snap["equity"], 1000.0 + snap["unrealized_pnl"], places=2)

            # TP touch: exit at tp with zero slip and maker fee 2 bps
            tp_px = row["tp_price"]
            ad._mids = {"BTC": tp_px + 1}
            r2 = venue_paper.tick_venue_paper(self.conn, "dydx", self.full_cfg, adapter=ad, now_ms=NOW_MS + 60_000)
            self.assertEqual(r2["closed"], 1)
            closed = self.conn.execute("SELECT * FROM venue_paper_closed WHERE venue='dydx'").fetchall()
            self.assertEqual(len(closed), 1)
            self.assertEqual(closed[0]["reason"], "take_profit")
            self.assertAlmostEqual(closed[0]["exit_price"], tp_px, places=5)
            self.assertGreater(closed[0]["pnl"], 2.8)  # 3% TP on ~$100 notional (~$3 gross) minus maker fees

    def test_stop_loss_uses_slip_and_taker_fee(self):
        ad = FakeAdapter(mids={"BTC": 100.0})
        with mock.patch("autotrader.venue_paper.time.time", return_value=NOW_MS / 1000):
            venue_paper.tick_venue_paper(self.conn, "dydx", self.full_cfg, adapter=ad, now_ms=NOW_MS)
            row = self.conn.execute("SELECT * FROM venue_paper_positions WHERE venue='dydx'").fetchone()
            ad._mids = {"BTC": row["sl_price"] - 5.0}
            venue_paper.tick_venue_paper(self.conn, "dydx", self.full_cfg, adapter=ad, now_ms=NOW_MS + 60_000)
            closed = self.conn.execute("SELECT * FROM venue_paper_closed WHERE venue='dydx'").fetchone()
            self.assertEqual(closed["reason"], "stop_loss")
            # exit_slip for BUY applies downward slip on sl_price
            self.assertLess(closed["exit_price"], row["sl_price"])
            self.assertLess(closed["pnl"], -1.5)  # loss slightly larger than nominal $1.5 risk due to fees + slip

    def test_kill_switch_closes_and_blocks_reentry_until_resumed(self):
        ad = FakeAdapter(mids={"BTC": 100.0})
        with mock.patch("autotrader.venue_paper.get_venue", return_value=ad), \
                mock.patch("autotrader.venue_paper.load_config", return_value=self.full_cfg):
            venue_paper.tick_venue_paper(self.conn, "dydx", self.full_cfg, adapter=ad, now_ms=NOW_MS)
            self.assertEqual(len(self.conn.execute("SELECT * FROM venue_paper_positions").fetchall()), 1)

            res = venue_paper.perform_venue_action(self.conn, "dydx", "toggle-off")
            self.assertFalse(res["running"])
            self.assertEqual(res["closed_positions"], 1)
            self.assertEqual(len(self.conn.execute("SELECT * FROM venue_paper_positions").fetchall()), 0)
            last = self.conn.execute("SELECT * FROM venue_paper_closed ORDER BY id DESC").fetchone()
            self.assertEqual(last["reason"], "manual_stop")

            # Even if tick runs while stopped, it must not open new positions
            r = venue_paper.tick_venue_paper(self.conn, "dydx", self.full_cfg, adapter=ad, now_ms=NOW_MS + 3600_000)
            self.assertFalse(r["running"])
            self.assertEqual(r["opened"], 0)

            venue_paper.perform_venue_action(self.conn, "dydx", "toggle-on")
            self.assertEqual(storage.kv_get(self.conn, "vp_running_dydx"), "1")


if __name__ == "__main__":
    unittest.main()
