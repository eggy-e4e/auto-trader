import unittest

from autotrader.models.soccer import norm_team
from autotrader.models.tennis import elo_expected, norm_name
from autotrader.polymarket.fees import taker_fee
from autotrader.polymarket.rules import classify_tennis_rules
from autotrader.risk.hyperliquid import evaluate_perp_order
from autotrader.risk.polymarket import evaluate_bet

PM_CFG = {
    "min_shares": 5, "fixed_shares": 5, "max_stake_usd": 4.0, "max_price": 0.80, "min_price": 0.05,
    "min_liquidity_usd": 5000, "max_spread": 0.03, "max_exposure_per_match_usd": 4.0,
    "max_total_exposure_usd": 25.0, "max_open_positions": 12, "daily_loss_limit_usd": 6.0,
    "max_drawdown_usd": 24.0, "bankroll_initial_usd": 68.3,
    "combos": {"enabled": False, "max_legs": 2, "monthly_budget_usd": 5.0},
}

PORT = {
    "open_exposure_total": 0.0, "match_exposure": {}, "open_count": 0,
    "daily_realized_pnl": 0.0, "equity": 68.3, "peak_equity": 68.3,
}


class TestPolymarketRisk(unittest.TestCase):
    def cand(self, **kw):
        c = {"price": 0.45, "shares": 5, "stake": 2.25, "match_key": "m1", "spread": 0.01,
             "liquidity": 50000, "rules_known": True}
        c.update(kw)
        return c

    def test_price_cap_blocks_favorites(self):
        self.assertTrue(evaluate_bet(self.cand(price=0.45, stake=2.25), PORT, PM_CFG).ok)
        # 0.85 exceeds 0.80 price ceiling
        d = evaluate_bet(self.cand(price=0.85, stake=4.25), PORT, PM_CFG)
        self.assertFalse(d.ok)

    def test_min_shares_and_rules(self):
        self.assertFalse(evaluate_bet(self.cand(shares=4, stake=1.8), PORT, PM_CFG).ok)
        self.assertFalse(evaluate_bet(self.cand(rules_known=False), PORT, PM_CFG).ok)

    def test_match_and_daily_loss_caps(self):
        port = dict(PORT, match_exposure={"m1": 2.5})
        self.assertFalse(evaluate_bet(self.cand(stake=2.0), port, PM_CFG).ok)
        port2 = dict(PORT, daily_realized_pnl=-6.1)
        self.assertFalse(evaluate_bet(self.cand(), port2, PM_CFG).ok)

    def test_combo_disabled_by_default(self):
        self.assertFalse(evaluate_bet(self.cand(is_combo=True, legs=2), PORT, PM_CFG).ok)

    def test_sticky_halt_blocks(self):
        self.assertFalse(evaluate_bet(self.cand(), PORT, PM_CFG, halted=True).ok)


HL_CFG = {
    "paper_capital_usd": 80.0, "leverage": 2.0, "max_leverage": 3.0, "margin_mode": "isolated",
    "min_order_notional_usd": 10.0, "max_risk_per_trade_usd": 1.60, "min_stop_bps": 30.0,
    "max_margin_per_position_usd": 20.0, "max_open_positions": 1, "daily_loss_limit_usd": 4.0,
    "max_drawdown_usd": 24.0,
}
HL_STATE = {"equity": 80.0, "peak_equity": 80.0, "open_positions": 0, "daily_realized_pnl": 0.0}


class TestHyperliquidRisk(unittest.TestCase):
    def test_entry_rules(self):
        good = {"side": "BUY", "price": 100.0, "size": 0.4, "sl_price": 99.7, "leverage": 2.0}  # $40 notional, 30bps stop, $1.20 risk
        self.assertTrue(evaluate_perp_order(good, HL_STATE, HL_CFG).ok)
        # no stop loss
        self.assertFalse(evaluate_perp_order(dict(good, sl_price=None), HL_STATE, HL_CFG).ok)
        # tight 10bps stop -> fee squeeze
        self.assertFalse(evaluate_perp_order(dict(good, sl_price=99.9), HL_STATE, HL_CFG).ok)
        # below $10 min notional
        self.assertFalse(evaluate_perp_order(dict(good, size=0.05), HL_STATE, HL_CFG).ok)
        # cross margin forbidden
        self.assertFalse(evaluate_perp_order(dict(good, margin_mode="cross"), HL_STATE, HL_CFG).ok)
        # leverage > 3 forbidden
        self.assertFalse(evaluate_perp_order(dict(good, leverage=5.0), HL_STATE, HL_CFG).ok)

    def test_reduce_only_never_blocked(self):
        ro = {"side": "SELL", "size": 0.1, "price": 100.0, "reduce_only": True}
        self.assertTrue(evaluate_perp_order(ro, HL_STATE, HL_CFG, halted=True).ok)


class TestFeesAndRules(unittest.TestCase):
    def test_sports_fee(self):
        self.assertAlmostEqual(taker_fee(100, 0.5), 1.25, places=4)
        self.assertAlmostEqual(taker_fee(5, 0.45), 0.06188, places=4)

    def test_tennis_rules_parser(self):
        desc = (
            "This market refers to the tennis match between A and B.\n"
            "If the match is canceled (not played at all), ends in a tie, or a winner has not been determined by November 29, 2026, 11:59 PM ET (14 days after the scheduled start), this market will resolve to 50-50.\n"
            "If the match begins but is not completed, and one player advances due to the opponent's retirement, default, or disqualification, this market will resolve to the player who advances.\n"
            "If the match ends in a walkover (player withdraws before the start and the other advances automatically), this market will resolve to 50-50."
        )
        r = classify_tennis_rules(desc)
        self.assertTrue(r["known"])
        self.assertTrue(r["retirement_advancer"])
        self.assertEqual(r["walkover_mode"], "50_50")
        self.assertEqual(r["deadline_days"], 14)
        self.assertFalse(classify_tennis_rules("")["known"])


class TestNames(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(norm_name("Juan Manuel Cerúndolo"), "juan manuel cerundolo")
        self.assertEqual(norm_team("Aston Villa FC"), "aston villa")
        self.assertEqual(norm_team("Brighton & Hove Albion FC"), "brighton")
        self.assertEqual(norm_team("Hull City AFC"), "hull")

    def test_soccer_never_matches_team_against_itself(self):
        from autotrader.models.soccer import SoccerPoisson
        soc = SoccerPoisson()
        soc.leagues = {
            "E0": {
                "mu": 1.4, "ha": 1.3, "emp_draw": 0.26,
                "teams": {
                    "Hull": {"att": 1.0, "def": 1.0, "div": "E0"},
                    "Liverpool": {"att": 1.5, "def": 0.8, "div": "E0"},
                },
            }
        }
        soc.team_index = {"hull": "Hull", "liverpool": "Liverpool"}
        self.assertIsNone(soc.predict("Hull City AFC", "Hull", "E0"))
        self.assertIsNotNone(soc.predict("Hull City AFC", "Liverpool FC", "E0"))


if __name__ == "__main__":
    unittest.main()
