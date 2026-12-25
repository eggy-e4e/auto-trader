import unittest

from autotrader.backtest_hl import (
    build_signal,
    default_port_cfg,
    map_tf_signals_to_1m,
    monte_carlo_bootstrap,
    resample_1m_to_tf,
    run_portfolio_backtest,
    summarize_trades,
)

COST_ZERO = {"slip_bps": {"BTC": 0.0}, "taker_fee_bps": 0.0, "maker_fee_bps": 0.0, "stop_slip_bps": 0.0, "tp_slip_bps": 0.0}


def synth_cd(bars):
    # bars: list of (o, h, l, c) starting at t=0 step 60s
    return {
        "BTC": {
            "t": [i * 60000 for i in range(len(bars))],
            "o": [b[0] for b in bars], "h": [b[1] for b in bars],
            "l": [b[2] for b in bars], "c": [b[3] for b in bars], "v": [1.0] * len(bars),
        }
    }


def run_one(cd, k_sig, side, stop_frac=0.01, exit_cfg=None, cost=COST_ZERO, port_over=None, entry_mode="taker"):
    n = len(cd["BTC"]["t"])
    dirs = [0] * n
    sfr = [0.0] * n
    ref = [0.0] * n
    atr = [0.0] * n
    dirs[k_sig] = side
    sfr[k_sig] = stop_frac
    ref[k_sig] = cd["BTC"]["o"][k_sig]
    pc = default_port_cfg()
    pc.update({"risk_per_trade_usd": 1.2, "max_margin_per_position_usd": 20.0, "leverage": 5.0,
               "daily_loss_limit_usd": 100.0, "max_drawdown_usd": 100.0, "cooldown_minutes": 0.0})
    if port_over:
        pc.update(port_over)
    exit_cfg = dict({"tp_rr": 2.0}, **(exit_cfg or {}))
    tr, meta = run_portfolio_backtest(cd, {"BTC": dirs}, {"BTC": sfr}, {"BTC": ref}, {"BTC": atr},
                                      cost, pc, exit_cfg=exit_cfg, entry_mode=entry_mode)
    return tr, meta


class TestBacktestEngine(unittest.TestCase):
    def test_resample_alignment_no_lookahead(self):
        t = [i * 60000 for i in range(60)]  # 1 hour of 1m bars
        c = [100.0 + i for i in range(60)]
        tf = resample_1m_to_tf(t, c, c, c, c, [1.0] * 60, 15 * 60000)
        self.assertEqual(len(tf["t"]), 4)
        # At 1m bar k=15 (t=15m, exact close of 0th 15m bar), last closed tf index must be 0
        self.assertEqual(tf["idx_for_1m"][14], -1)
        self.assertEqual(tf["idx_for_1m"][15], 0)
        dirs_t = [0] * 4
        dirs_t[0] = 1
        m = map_tf_signals_to_1m(t, tf, dirs_t, [0.01] * 4, [1.0] * 4)
        self.assertEqual(m["dirs"][15], 1)
        self.assertEqual(m["dirs"][16], 0)
        # Perturbing future tf bars never changes past signals
        s1, _, _ = build_signal(tf, "ema_cross", {"fast": 1, "slow": 3, "fixed_stop_bps": 50})
        tf2 = {k: list(v) if isinstance(v, list) else v for k, v in tf.items()}
        for key in ("o", "h", "l", "c"):
            for j in range(2, len(tf2[key])):
                tf2[key][j] *= 1000.0
        s2, _, _ = build_signal(tf2, "ema_cross", {"fast": 1, "slow": 3, "fixed_stop_bps": 50})
        self.assertEqual(s1[:2], s2[:2])

    def test_sl_first_tie_break_on_same_bar(self):
        # Enter BUY at open 100 on bar 1 with 1% SL (99) and 2% TP (102); bar 1 touches both -> SL wins
        bars = [(100.0, 100.0, 100.0, 100.0), (100.0, 103.0, 98.0, 101.0), (101.0, 101.0, 101.0, 101.0)]
        tr, _ = run_one(synth_cd(bars), 1, 1, stop_frac=0.01)
        self.assertEqual(len(tr), 1)
        self.assertEqual(tr[0]["reason"], "stop_loss")
        self.assertLess(tr[0]["pnl"], 0)

    def test_gap_down_stop_fills_at_open_not_trigger(self):
        bars = [
            (100.0, 100.0, 100.0, 100.0),
            (100.0, 100.1, 99.9, 100.0),  # entry bar, no touch
            (96.0, 96.5, 95.0, 96.2),     # gaps below SL=99 -> fill at 96 open, NOT 99
        ]
        tr, _ = run_one(synth_cd(bars), 1, 1, stop_frac=0.01)
        self.assertEqual(tr[0]["reason"], "stop_loss")
        self.assertAlmostEqual(tr[0]["exit_px"], 96.0, places=4)

    def test_exact_fee_and_accounting_identity(self):
        cost = {"slip_bps": {"BTC": 0.0}, "taker_fee_bps": 4.5, "maker_fee_bps": 1.5, "stop_slip_bps": 0.0, "tp_slip_bps": 0.0}
        bars = [(100.0, 100.0, 100.0, 100.0)] * 10
        tr, meta = run_one(synth_cd(bars), 1, 1, stop_frac=0.004, exit_cfg={"tp_rr": 2.0, "time_stop_1m_bars": 2}, cost=cost)
        self.assertEqual(len(tr), 1)
        t = tr[0]
        self.assertAlmostEqual(t["pnl"], -(t["fees"]), places=4)
        self.assertAlmostEqual(t["notional"], 100.0, delta=0.5)  # $20 margin * 5x (margin cap binds at 40bps stop)
        self.assertAlmostEqual(meta["final_equity"] - 80.0, t["pnl"], places=3)

    def test_maker_entry_requires_penetration(self):
        bars = [(100.0, 100.0, 100.0, 100.0)] * 10
        tr, meta = run_one(synth_cd(bars), 1, 1, stop_frac=0.01, entry_mode="maker")
        self.assertEqual(len(tr), 0)
        self.assertEqual(meta["funnel"]["maker_no_fill"], 1)

    def test_daily_loss_lockout_blocks_reentry(self):
        # Drop 0.6% every bar; signals every 4 bars re-enter after SL -> cumulative loss hits -$1 limit
        bars = [(100.0, 100.0, 99.4, 99.4)] * 60
        cd = synth_cd(bars)
        n = len(cd["BTC"]["t"])
        dirs = [0] * n
        for i in range(1, 50, 4):
            dirs[i] = 1
        sfr = [0.005] * n
        ref = [100.0] * n
        atr = [0.0] * n
        pc = default_port_cfg()
        pc.update({"daily_loss_limit_usd": 1.0, "max_drawdown_usd": 50.0, "cooldown_minutes": 0.0})
        tr, meta = run_portfolio_backtest(cd, {"BTC": dirs}, {"BTC": sfr}, {"BTC": ref}, {"BTC": atr}, COST_ZERO, pc)
        self.assertGreaterEqual(meta["daily_lockouts"], 1)
        total_loss = sum(t["pnl"] for t in tr)
        self.assertLessEqual(total_loss, -1.0)
        # After lockout, no further entries on same UTC day
        first_day_end = 86400000
        last_open = max(t["open_t"] for t in tr)
        self.assertTrue(all(t["close_t"] <= first_day_end for t in tr if t["open_t"] >= last_open or True))
        lockout_ts = [t["close_t"] for t in tr if sum(x["pnl"] for x in tr if x["close_t"] <= t["close_t"]) <= -1.0][0]
        self.assertTrue(all(t["open_t"] <= lockout_ts for t in tr))

    def test_cluster_and_max_open_caps_across_coins(self):
        base = default_port_cfg()
        base.update({"max_open_positions": 2, "cluster_max_positions": 1,
                     "correlation_clusters": {"majors": ["BTC", "ETH"], "other": ["SOL"]},
                     "daily_loss_limit_usd": 100.0, "max_drawdown_usd": 100.0})
        bars = [(100.0, 100.0, 100.0, 100.0)] * 20
        cd_one = synth_cd(bars)["BTC"]
        cd = {"BTC": cd_one, "ETH": dict(cd_one), "SOL": dict(cd_one)}
        dirs = {c: [0] * 20 for c in cd}
        dirs["BTC"][1] = 1
        dirs["ETH"][1] = 1  # same cluster as BTC, blocked by cluster_max=1
        dirs["SOL"][1] = 1  # other cluster -> fills up max_open=2
        dirs["BTC"][3] = 1
        sfr = {c: [0.005] * 20 for c in cd}
        ref = {c: [100.0] * 20 for c in cd}
        atr = {c: [0.0] * 20 for c in cd}
        cost3 = {"slip_bps": {"BTC": 0.0, "ETH": 0.0, "SOL": 0.0}, "taker_fee_bps": 4.5, "stop_slip_bps": 1.0, "tp_slip_bps": 1.0}
        tr, meta = run_portfolio_backtest(cd, dirs, sfr, ref, atr, cost3, base)
        self.assertEqual(meta["funnel"]["opened"], 2)
        self.assertEqual({t["coin"] for t in tr}, {"BTC", "SOL"})

    def test_monte_carlo_reproducible_and_bounded(self):
        tr = [{"pnl": 0.5 if i % 2 == 0 else -0.4} for i in range(60)]
        r1 = monte_carlo_bootstrap(tr, n_sims=1000, seed=7)
        r2 = monte_carlo_bootstrap(tr, n_sims=1000, seed=7)
        self.assertEqual(r1, r2)
        self.assertLess(r1["prob_loss"], 0.2)


class TestMakerTpAndEventsOverride(unittest.TestCase):
    COST_FEES = {"slip_bps": {"BTC": 0.0}, "taker_fee_bps": 4.5, "maker_fee_bps": 1.5, "stop_slip_bps": 1.5, "tp_slip_bps": 0.5}

    def test_maker_tp_fills_at_exact_tp_with_maker_fee(self):
        bars = [(100.0, 100.0, 100.0, 100.0)] * 2 + [(100.0, 103.0, 99.5, 101.0)] + [(101.0, 101.0, 101.0, 101.0)] * 5
        cd = synth_cd(bars)
        tr_t, _ = run_one(cd, 1, 1, stop_frac=0.01, cost=self.COST_FEES)
        tr_m, _ = run_one(cd, 1, 1, stop_frac=0.01, cost=self.COST_FEES, exit_cfg={"maker_tp": True})
        self.assertEqual(len(tr_t), 1)
        self.assertEqual(len(tr_m), 1)
        t_m = tr_m[0]
        self.assertEqual(t_m["reason"], "take_profit")
        self.assertAlmostEqual(t_m["exit_px"], t_m["tp_price"], places=6)
        size = t_m["size"]
        exp_entry_fee = size * t_m["entry_px"] * 4.5 / 10000.0
        exp_exit_fee = size * t_m["tp_price"] * 1.5 / 10000.0
        self.assertAlmostEqual(t_m["fees"], exp_entry_fee + exp_exit_fee, places=5)
        self.assertGreater(t_m["pnl"], tr_t[0]["pnl"])

    def test_maker_tp_still_uses_sl_first_tie_break_and_taker_sl_fee(self):
        bars = [(100.0, 100.0, 100.0, 100.0)] * 2 + [(100.0, 103.0, 98.0, 99.0)] + [(99.0, 99.0, 99.0, 99.0)] * 5
        cd = synth_cd(bars)
        tr, _ = run_one(cd, 1, 1, stop_frac=0.01, cost=self.COST_FEES, exit_cfg={"maker_tp": True})
        self.assertEqual(len(tr), 1)
        t = tr[0]
        self.assertEqual(t["reason"], "stop_loss")
        self.assertAlmostEqual(t["exit_px"], t["sl_price"] * (1 - 1.5 / 10000.0), places=5)
        exp_fees = t["size"] * t["entry_px"] * 4.5 / 10000.0 + t["size"] * t["exit_px"] * 4.5 / 10000.0
        self.assertAlmostEqual(t["fees"], exp_fees, places=5)

    def test_events_override_matches_standard_signal_arrays(self):
        bars = [(100.0 + (i % 7), 101.5 + (i % 7), 99.0 + (i % 7), 100.5 + (i % 7)) for i in range(200)]
        cd = synth_cd(bars)
        n = 200
        dirs = [0] * n
        for k in (5, 30, 60, 95):
            dirs[k] = 1
        sfr = [0.012] * n
        ref = list(cd["BTC"]["o"])
        atr = [0.8] * n
        pc = default_port_cfg()
        pc.update({"risk_per_trade_usd": 1.2, "max_margin_per_position_usd": 20.0, "leverage": 5.0,
                   "daily_loss_limit_usd": 100.0, "max_drawdown_usd": 100.0, "cooldown_minutes": 5.0})
        a = run_portfolio_backtest(cd, {"BTC": dirs}, {"BTC": sfr}, {"BTC": ref}, {"BTC": atr},
                                   self.COST_FEES, pc, exit_cfg={"tp_rr": 1.5})[0]
        ev = [None] * n
        for k in (5, 30, 60, 95):
            ev[k] = [("BTC", 1, 0.012, ref[k], cd["BTC"]["t"][k])]
        b = run_portfolio_backtest(cd, {"BTC": [0] * n}, {"BTC": sfr}, {"BTC": ref}, {"BTC": atr},
                                   self.COST_FEES, pc, exit_cfg={"tp_rr": 1.5}, events_override=ev)[0]
        self.assertEqual(a, b)
        self.assertGreater(len(a), 0)


if __name__ == "__main__":
    unittest.main()
