import unittest

from autotrader.backtest_hl import build_signal, default_port_cfg, run_portfolio_backtest
from autotrader.hl_portfolio import classify_coin_orders, entry_relative_pcts, make_bracket_orders
from autotrader.risk.hyperliquid import evaluate_perp_order


def _mk_tf(n=140):
    t0 = 1_700_000_000_000
    span = 300_000
    c, h, l, v = [], [], [], []
    for i in range(n):
        base = 100.0 + i * 0.05
        c.append(base)
        h.append(base + 0.2)
        l.append(base - 0.2)
        v.append(10.0)
    return {
        "t": [t0 + i * span for i in range(n)],
        "o": list(c), "h": h, "l": l, "c": c, "v": v,
        "close_t": [t0 + (i + 1) * span for i in range(n)],
    }


class TestVolBreakoutSignal(unittest.TestCase):
    def test_breakout_with_volume_spike(self):
        tf = _mk_tf(150)
        i = 120
        tf["c"][i] = max(tf["h"][i - 20:i]) + 5.0
        tf["h"][i] = tf["c"][i] + 0.1
        tf["v"][i] = 50.0
        dirs, _, _ = build_signal(tf, "vol_breakout", {"lookback": 20, "vol_lookback": 20, "vol_mult": 2.0})
        self.assertEqual(dirs[i], 1)
        self.assertTrue(all(d == 0 for j, d in enumerate(dirs) if j != i))

    def test_no_breakout_without_volume(self):
        tf = _mk_tf(150)
        tf["c"][120] = max(tf["h"][100:120]) + 5.0
        tf["h"][120] = tf["c"][120] + 0.1
        dirs, _, _ = build_signal(tf, "vol_breakout", {"lookback": 20, "vol_lookback": 20, "vol_mult": 2.0})
        self.assertTrue(all(d == 0 for d in dirs))

    def test_unknown_kind_raises(self):
        with self.assertRaises(ValueError):
            build_signal(_mk_tf(), "not_a_signal", {})


class TestBracketAndClassification(unittest.TestCase):
    def test_maker_tp_is_limit_trigger(self):
        orders, grp = make_bracket_orders("BTC", "BUY", 0.01, 49000.0, 51500.0, 4, maker_tp=True)
        self.assertEqual(grp, "positionTpsl")
        sl, tp = orders
        self.assertTrue(sl["reduce_only"] and tp["reduce_only"])
        self.assertFalse(sl["is_buy"])
        self.assertTrue(sl["order_type"]["trigger"]["isMarket"])
        self.assertFalse(tp["order_type"]["trigger"]["isMarket"])
        self.assertEqual(tp["limit_px"], 51500.0)
        self.assertEqual(tp["order_type"]["trigger"]["triggerPx"], 51500.0)

    def test_classify_ignores_resting_entries(self):
        fo = [
            {"coin": "ETH", "orderType": "Stop Market", "triggerPx": "100.0", "isTrigger": True},
            {"coin": "ETH", "orderType": "Take Profit Limit", "triggerPx": "120.0", "limitPx": "120.0", "isTrigger": True},
            {"coin": "ETH", "orderType": "Limit", "triggerPx": "0.0", "limitPx": "90.0", "isTrigger": False},
        ]
        sls, tps, entries = classify_coin_orders(fo, "ETH")
        self.assertEqual(len(sls), 1)
        self.assertEqual(len(tps), 1)
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["orderType"] == "Limit")

    def test_entry_relative_pcts_signs(self):
        p = entry_relative_pcts(100.0, "BUY", sl_px=98.0, tp_px=105.0, liq_px=80.0)
        self.assertAlmostEqual(p["sl_pct"], -2.0)
        self.assertAlmostEqual(p["tp_pct"], 5.0)
        self.assertAlmostEqual(p["liq_pct"], -20.0)
        ps = entry_relative_pcts(100.0, "SELL", sl_px=103.0, tp_px=91.0, liq_px=125.0)
        self.assertAlmostEqual(ps["sl_pct"], -3.0)
        self.assertAlmostEqual(ps["tp_pct"], 9.0)
        self.assertAlmostEqual(ps["liq_pct"], -25.0)


class TestExposureRiskFlags(unittest.TestCase):
    def _cfg(self):
        return {
            "margin_mode": "isolated", "leverage": 5.0, "max_leverage": 10.0,
            "min_order_notional_usd": 10.0, "min_stop_bps": 20.0,
            "max_risk_per_trade_usd": 2.5, "risk_per_trade_usd": 1.2,
            "max_margin_per_position_usd": 30.0, "max_margin_equity_frac": 0.0,
            "max_open_positions": 0, "daily_loss_limit_usd": 0.0, "max_drawdown_usd": 0.0,
            "risk_equity_frac": 1.0,
        }

    def test_relaxed_guards_allow_position(self):
        cfg = self._cfg()
        state = {"equity": 1000.0, "open_count": 6, "daily_pnl": -80.0, "margin_used": 800.0}
        order = {"coin": "SOL", "side": "BUY", "size": 1.0, "price": 100.0, "sl_price": 98.5, "leverage": 7.0}
        dec = evaluate_perp_order(order, state, cfg, halted=False)
        self.assertTrue(dec.ok, dec.reason)

    def test_sl_still_required(self):
        cfg = self._cfg()
        state = {"equity": 1000.0, "open_count": 0, "daily_pnl": 0.0, "margin_used": 0.0}
        order = {"coin": "SOL", "side": "BUY", "size": 1.0, "price": 100.0, "sl_price": None, "leverage": 7.0}
        self.assertFalse(evaluate_perp_order(order, state, cfg, halted=False).ok)



class TestNoSameCoinOverwrite(unittest.TestCase):
    def test_second_signal_does_not_erase_open_position(self):
        n = 120
        t0 = 1_700_000_000_000
        o = [100.0 for _ in range(n)]
        c = [99.99 for _ in range(n)]
        h = [100.01 for _ in range(n)]
        l = [99.98 for _ in range(n)]
        t = [t0 + i * 60_000 for i in range(n)]
        cd = {"BTC": {"t": t, "o": o, "h": h, "l": l, "c": c}}
        port = default_port_cfg()
        port.update({"cooldown_minutes": 0, "daily_loss_limit_usd": 0, "max_drawdown_usd": 0,
                     "max_open_positions": 5, "watch_coins": ["BTC"]})
        cost = {"taker_fee_bps": 4.5, "maker_fee_bps": 1.5, "slip_bps": {"BTC": 1.0}, "stop_slip_bps": 1.0, "tp_slip_bps": 0.5}
        ev = [None] * n
        ev[10] = [("BTC", 1, 0.02, o[10], t[10] - 1)]
        ev[20] = [("BTC", 1, 0.02, o[20], t[20] - 1)]
        exit_cfg = {"tp_rr": 2.0, "exit_on_signal_flip": False, "direction": "both", "maker_tp": False}
        tr, meta = run_portfolio_backtest(cd, {}, {}, {}, {}, cost, port, exit_cfg=exit_cfg,
                                          start_idx=1, end_idx=n, events_override=ev)
        self.assertTrue(all(tr_row["open_t"] == t[10] for tr_row in tr), "bar-20 signal must not overwrite bar-10 position")
        self.assertGreaterEqual(meta["funnel"]["slot_or_cluster"], 1)


class TestPyramidTasteScale(unittest.TestCase):
    def test_spec_disabled_without_pyramid_block(self):
        from autotrader.hl_portfolio import pyramid_spec
        self.assertIsNone(pyramid_spec({"kind": "donchian"}))
        s = pyramid_spec({"pyramid": {"starter_frac": 0.5, "add_r": [0.6, 1.4], "add_mult": [1.0, 0.7]}})
        self.assertEqual(s["max_adds"], 2)
        self.assertAlmostEqual(s["starter_frac"], 0.5)

    def test_long_sl_ratchet_locks_profit_and_never_loosens(self):
        from autotrader.hl_portfolio import pyramid_sl_after_add
        # init 10.0, R = 0.25 (250bp). Add1 at +0.6R (10.15), equal size -> avg ~10.075
        sl1 = pyramid_sl_after_add("BUY", 10.0, 0.25, 10.075, 9.75, 1)
        self.assertGreater(sl1, 9.75)
        self.assertAlmostEqual(sl1, 10.0 + 0.05 * 0.25, places=6)  # floor locks +0.05R
        # Even if market pulls back below avg, stop never drops below prev_sl
        sl_pull = pyramid_sl_after_add("BUY", 10.0, 0.25, 9.80, sl1, 1)
        self.assertGreaterEqual(sl_pull, sl1)
        # Add2 at +1.4R -> blended avg ~10.19, stop goes above blended breakeven
        sl2 = pyramid_sl_after_add("BUY", 10.0, 0.25, 10.19, sl1, 2)
        self.assertGreater(sl2, 10.19)

    def test_short_sl_ratchet_mirrors_long(self):
        from autotrader.hl_portfolio import pyramid_sl_after_add
        # init 10.0 short, R = 0.25, initial SL 10.25. Add1 avg 9.925
        sl1 = pyramid_sl_after_add("SELL", 10.0, 0.25, 9.925, 10.25, 1)
        self.assertLess(sl1, 10.25)
        self.assertAlmostEqual(sl1, 10.0 - 0.05 * 0.25, places=6)
        sl2 = pyramid_sl_after_add("SELL", 10.0, 0.25, 9.81, sl1, 2)
        self.assertAlmostEqual(sl2, 9.81 * (1 - 0.0008), places=6)


class TestEnsureProtectiveWithSqliteRow(unittest.TestCase):
    def test_reprotect_handles_sqlite_row_and_resting_status(self):
        import sqlite3
        from unittest import mock
        import autotrader.live_hl_testnet as L

        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE t (coin TEXT, sl_price REAL, tp_price REAL)")
        db.execute("CREATE TABLE signal_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, module TEXT, ref TEXT, action TEXT, reason TEXT, detail TEXT)")
        db.execute("INSERT INTO t VALUES ('SOL', 97.0, 108.0)")
        db.commit()
        row = db.execute("SELECT * FROM t").fetchone()

        cfg = {"min_stop_bps": 30, "tp_rr_multiple": 2.0, "maker_tp": True, "mandates": {}}
        pos = {"coin": "SOL", "szi": "1.0", "entryPx": "100.0"}
        resting_resp = {"status": "ok", "response": {"data": {"statuses": [{"resting": {"oid": 1}}, {"resting": {"oid": 2}}]}}}
        with mock.patch.object(L, "_place_brackets", return_value=True) as m_pb:
            ok = L._ensure_protective(db, None, None, None, pos, 2, cfg, db_row=row, frontend_orders=[])
        self.assertTrue(ok)
        self.assertEqual(m_pb.call_count, 2)  # missing SL and missing TP both placed using DB prices

        fake_aex = mock.Mock()
        fake_aex.bulk_orders.return_value = resting_resp
        ok_br = L._place_brackets(db, fake_aex, "SOL", "BUY", 1.0, 97.0, 108.0, 2)
        self.assertTrue(ok_br)


if __name__ == "__main__":
    unittest.main()
