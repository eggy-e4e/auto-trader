import unittest

import hyperliquid.utils.constants as C

from autotrader.live_hl_testnet import (
    assert_testnet_url,
    build_brackets,
    cluster_allows_new_position,
    effective_leverage,
    ema_cross,
    format_price,
    format_size,
    orphan_adoption_values,
    position_open_ts_ms,
    size_position,
)
from autotrader.risk.hyperliquid import evaluate_perp_order

TN_CFG = {
    "margin_mode": "isolated", "leverage": 5.0, "max_leverage": 10.0,
    "max_margin_per_position_usd": 20.0, "min_order_notional_usd": 10.0,
    "risk_per_trade_usd": 1.2, "max_risk_per_trade_usd": 1.6, "min_stop_bps": 30.0,
    "tp_rr_multiple": 2.0, "max_open_positions": 1, "daily_loss_limit_usd": 4.0, "max_drawdown_usd": 24.0,
    "paper_capital_usd": 80.0,
}
STATE = {"equity": 80.0, "peak_equity": 80.0, "open_positions": 0, "daily_realized_pnl": 0.0}


class TestHlTestnetHelpers(unittest.TestCase):
    def test_refuses_mainnet_or_other_urls(self):
        self.assertEqual(assert_testnet_url(C.TESTNET_API_URL), C.TESTNET_API_URL)
        for bad in [C.MAINNET_API_URL, "https://api.hyperliquid.xyz", "http://localhost:8545", ""]:
            with self.assertRaises(ValueError):
                assert_testnet_url(bad)

    def test_price_and_size_tick_rules(self):
        self.assertEqual(format_price(48395.42, 5), 48395.0)
        self.assertEqual(format_price(1542.34, 4), 1542.3)
        self.assertEqual(format_size(0.0123456, 4), 0.0123)
        self.assertEqual(format_size(0.000009, 5), 0.0)

    def test_risk_first_sizing_5x_and_10x(self):
        size5, not5, m5, r5 = size_position(50000.0, 0.003, 5.0, TN_CFG, 5, 80.0)
        self.assertLessEqual(m5, 20.0 + 1e-6)
        self.assertLessEqual(r5, 1.2 + 1e-6)
        self.assertAlmostEqual(not5, 100.0, places=1)

        size10, not10, m10, r10 = size_position(50000.0, 0.003, 10.0, TN_CFG, 5, 80.0)
        self.assertLessEqual(m10, 20.0 + 1e-6)
        self.assertLessEqual(r10, 1.2 + 1e-6)
        self.assertAlmostEqual(not10, 200.0, places=1)

        # Wide stop: risk budget binds before margin cap at 10x
        _, not10_wide, m10_wide, r10_wide = size_position(50000.0, 0.015, 10.0, TN_CFG, 5, 80.0)
        self.assertLessEqual(r10_wide, 1.2 + 1e-6)
        self.assertLessEqual(m10_wide, 20.0 + 1e-6)
        self.assertLess(not10_wide, 200.0)

        # Tiny equity min-notional guard
        z = size_position(50000.0, 0.5, 10.0, TN_CFG, 5, 80.0)
        self.assertEqual(z[0], 0.0)

    def test_brackets_sides(self):
        sl_b, tp_b = build_brackets(50000.0, "BUY", 0.003, 2.0, 5)
        self.assertLess(sl_b, 50000.0)
        self.assertGreater(tp_b, 50000.0)
        sl_s, tp_s = build_brackets(50000.0, "SELL", 0.003, 2.0, 5)
        self.assertGreater(sl_s, 50000.0)
        self.assertLess(tp_s, 50000.0)

    def test_ema_cross_signals(self):
        down = [100.0 - i * 0.5 for i in range(60)]
        seq = down + [down[-1] + 2.0 * k for k in range(1, 20)]
        cut_buy = next(i for i in range(61, len(seq) + 1) if ema_cross(seq[:i], 12, 48) == "BUY")
        self.assertEqual(ema_cross(seq[:cut_buy], 12, 48), "BUY")

        up = [100.0 + i * 0.5 for i in range(60)]
        seq2 = up + [up[-1] - 2.0 * k for k in range(1, 20)]
        cut_sell = next(i for i in range(61, len(seq2) + 1) if ema_cross(seq2[:i], 12, 48) == "SELL")
        self.assertEqual(ema_cross(seq2[:cut_sell], 12, 48), "SELL")

        flat = [100.0] * 80
        self.assertIsNone(ema_cross(flat, 12, 48))

    def test_cluster_and_leverage_clamp_rules(self):
        cfg = dict(TN_CFG, max_open_positions=2, cluster_max_positions=1, correlation_clusters={
            "l1_majors": ["BTC", "ETH", "SOL", "NEAR"],
            "idiosyncratic": ["HYPE", "XMR"],
        })
        self.assertTrue(cluster_allows_new_position("BTC", [], cfg))
        self.assertFalse(cluster_allows_new_position("ETH", ["BTC"], cfg))
        self.assertFalse(cluster_allows_new_position("SOL", ["BTC"], cfg))
        self.assertTrue(cluster_allows_new_position("HYPE", ["BTC"], cfg))
        self.assertFalse(cluster_allows_new_position("XMR", ["HYPE"], cfg))
        self.assertTrue(cluster_allows_new_position("XMR", ["BTC"], cfg))
        self.assertFalse(cluster_allows_new_position("XMR", ["BTC", "HYPE"], cfg))

        self.assertEqual(effective_leverage(10.0, 10.0, 5), 5)
        self.assertEqual(effective_leverage(10.0, 10.0, 40), 10)
        self.assertEqual(effective_leverage(5.0, 10.0, 25), 5)
        self.assertEqual(effective_leverage(10.0, 10.0, 3), 3)

    def test_risk_gate_allows_5_to_10x_isolated_rejects_out_of_bounds(self):
        base = {"side": "BUY", "price": 100.0, "size": 1.0, "sl_price": 99.5, "leverage": 5.0, "margin_mode": "isolated"}
        self.assertTrue(evaluate_perp_order(base, STATE, TN_CFG).ok)
        ten = dict(base, leverage=10.0, size=2.0, sl_price=99.5)
        self.assertTrue(evaluate_perp_order(ten, STATE, TN_CFG).ok)
        self.assertFalse(evaluate_perp_order(dict(ten, leverage=11.0), STATE, TN_CFG).ok)
        self.assertFalse(evaluate_perp_order(dict(ten, margin_mode="cross"), STATE, TN_CFG).ok)
        wide_10x = dict(ten, size=0.1, sl_price=94.0)  # 6% stop on 10x isolated too close to liq
        self.assertFalse(evaluate_perp_order(wide_10x, STATE, TN_CFG).ok)


    def test_position_open_ts_from_fills(self):
        fills = [
            {"time": 1000, "tid": 1, "side": "B", "sz": "0.25"},
            {"time": 2000, "tid": 2, "side": "A", "sz": "0.25"},
            {"time": 3000, "tid": 3, "side": "A", "sz": "0.25"},
            {"time": 4000, "tid": 4, "side": "A", "sz": "0.05"},
        ]
        self.assertEqual(position_open_ts_ms(fills, "-0.30"), 3000)
        self.assertEqual(position_open_ts_ms(fills[:1], "0.25"), 1000)

    def test_orphan_adoption_uses_live_triggers_and_position(self):
        pos = {"coin": "XMR", "szi": "-0.25", "entryPx": "390.29", "leverage": {"value": 5}, "marginUsed": "19.35"}
        fo = [
            {"coin": "XMR", "orderType": "Stop Market", "triggerPx": "391.46"},
            {"coin": "XMR", "orderType": "Take Profit Market", "triggerPx": "387.95"},
        ]
        vals = orphan_adoption_values("XMR", pos, fo, 1798173646014, TN_CFG, 2)
        self.assertEqual(vals[1:6], ("SELL", 0.25, 390.29, 391.46, 387.95))
        self.assertEqual(vals[6], 5.0)
        self.assertAlmostEqual(vals[7], 19.35)
        self.assertEqual(vals[10], 1798173646014)
        # Fallback brackets when triggers missing are on correct side
        vals2 = orphan_adoption_values("XMR", pos, [], 1798173646014, TN_CFG, 2)
        self.assertGreater(vals2[4], 390.29)
        self.assertLess(vals2[5], 390.29)


if __name__ == "__main__":
    unittest.main()
