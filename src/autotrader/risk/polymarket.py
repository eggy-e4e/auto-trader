from dataclasses import dataclass


@dataclass
class RiskDecision:
    ok: bool
    reason: str = ""


def evaluate_bet(cand, portfolio, pm_cfg, halted=False):
    """cand: price, shares, stake, match_key, spread, liquidity, rules_known, is_combo, legs, minutes_to_start.
    portfolio: open_exposure_total, match_exposure {match_key: usd}, open_count, daily_realized_pnl, equity, peak_equity.
    """
    if halted:
        return RiskDecision(False, "sticky risk halt active (manual reset required)")

    shares = float(cand.get("shares", 0))
    price = float(cand.get("price", 0))
    stake = float(cand.get("stake", shares * price))
    min_shares = float(pm_cfg["min_shares"])

    if shares < min_shares - 1e-9:
        return RiskDecision(False, f"shares {shares:g} below min {min_shares:g}")
    if stake > pm_cfg["max_stake_usd"] + 1e-9:
        return RiskDecision(False, f"stake ${stake:.3f} exceeds ${pm_cfg['max_stake_usd']:.2f} cap")
    if price > pm_cfg["max_price"] or price < pm_cfg["min_price"]:
        return RiskDecision(False, f"price {price} outside [{pm_cfg['min_price']}, {pm_cfg['max_price']}]")
    if not cand.get("rules_known", False):
        return RiskDecision(False, "unrecognized or unverified resolution rules")
    if cand.get("spread", 0) > pm_cfg["max_spread"] + 1e-9:
        return RiskDecision(False, f"spread {cand.get('spread')} exceeds {pm_cfg['max_spread']}")
    if cand.get("liquidity", 0) < pm_cfg["min_liquidity_usd"]:
        return RiskDecision(False, f"liquidity below ${pm_cfg['min_liquidity_usd']}")

    if portfolio["open_exposure_total"] + stake > pm_cfg["max_total_exposure_usd"] + 1e-9:
        return RiskDecision(False, "total open exposure cap reached")
    mk = cand["match_key"]
    if portfolio["match_exposure"].get(mk, 0.0) + stake > pm_cfg["max_exposure_per_match_usd"] + 1e-9:
        return RiskDecision(False, "per-match exposure cap reached")
    if portfolio["open_count"] >= pm_cfg["max_open_positions"]:
        return RiskDecision(False, "max concurrent open positions reached")
    if portfolio["daily_realized_pnl"] <= -pm_cfg["daily_loss_limit_usd"]:
        return RiskDecision(False, "daily loss limit reached")

    peak = portfolio.get("peak_equity", pm_cfg["bankroll_initial_usd"])
    equity = portfolio.get("equity", pm_cfg["bankroll_initial_usd"])
    if (peak - equity) >= pm_cfg["max_drawdown_usd"]:
        return RiskDecision(False, "max drawdown breached")

    if cand.get("is_combo"):
        c = pm_cfg["combos"]
        if not c["enabled"]:
            return RiskDecision(False, "combos disabled")
        if int(cand.get("legs", 0)) > c["max_legs"] or int(cand.get("legs", 0)) < 2:
            return RiskDecision(False, "combo leg count outside policy")
        if portfolio.get("combo_spend_month", 0.0) + stake > c["monthly_budget_usd"] + 1e-9:
            return RiskDecision(False, "monthly combo budget exceeded")

    return RiskDecision(True, "ok")


def compute_shares(price, pm_cfg):
    fixed = pm_cfg.get("fixed_shares")
    if fixed:
        return float(fixed)
    max_s = pm_cfg["max_stake_usd"]
    sh = max(pm_cfg["min_shares"], int(max_s / price * 100) / 100)
    return sh if sh * price <= max_s + 1e-9 else 0.0
