from dataclasses import dataclass


@dataclass
class HlDecision:
    ok: bool
    reason: str = ""


def evaluate_perp_order(order, state, hl_cfg, halted=False):
    """Reduce-only exits are never blocked by risk limits (except malformed orders)."""
    if order.get("reduce_only"):
        if float(order.get("size", 0)) <= 0:
            return HlDecision(False, "reduce-only order has zero size")
        return HlDecision(True, "reduce-only exit allowed")

    if halted:
        return HlDecision(False, "sticky HL risk halt active (manual reset required)")

    notional = float(order["size"]) * float(order["price"])
    entry = float(order["price"])
    sl = order.get("sl_price")
    leverage = float(order.get("leverage", hl_cfg["leverage"]))

    if order.get("margin_mode", hl_cfg["margin_mode"]) != "isolated":
        return HlDecision(False, "only isolated margin allowed")
    if leverage <= 0 or leverage > hl_cfg["max_leverage"] + 1e-9:
        return HlDecision(False, f"leverage {leverage} exceeds max {hl_cfg['max_leverage']}")
    if notional < hl_cfg["min_order_notional_usd"] - 1e-6:
        return HlDecision(False, f"notional ${notional:.2f} below $10 exchange minimum")
    if sl is None or float(sl) <= 0:
        return HlDecision(False, "stop-loss required on every entry")

    side = order["side"]
    entry_f, sl_f = entry, float(sl)
    if (side == "BUY" and sl_f >= entry_f) or (side == "SELL" and sl_f <= entry_f):
        return HlDecision(False, "stop-loss on wrong side of entry")

    stop_dist_frac = abs(entry_f - sl_f) / entry_f
    stop_bps = stop_dist_frac * 10_000
    if stop_bps < hl_cfg["min_stop_bps"] - 1e-9:
        return HlDecision(False, f"stop distance {stop_bps:.1f} bps below min {hl_cfg['min_stop_bps']} bps (fee squeeze)")
    max_stop_bps_for_lev = 10_000.0 * (0.5 / leverage)
    if stop_bps > max_stop_bps_for_lev + 1e-9:
        return HlDecision(False, f"stop {stop_bps:.0f}bps too wide for {leverage:g}x isolated (max {max_stop_bps_for_lev:.0f}bps before liq buffer)")

    risk_usd = order["size"] * abs(entry_f - sl_f)
    if risk_usd > min(hl_cfg["max_risk_per_trade_usd"], state["equity"] * float(hl_cfg.get("risk_equity_frac", 0.02))) + 1e-6:
        return HlDecision(False, f"risk ${risk_usd:.2f} exceeds per-trade risk budget")

    margin = notional / leverage
    if margin > hl_cfg["max_margin_per_position_usd"] + 1e-6:
        return HlDecision(False, f"margin ${margin:.2f} exceeds cap")
    margin_frac = float(hl_cfg.get("max_margin_equity_frac", 0.35))
    if margin_frac > 0 and margin > state["equity"] * margin_frac + 1e-6:
        return HlDecision(False, f"margin exceeds {margin_frac*100:.0f}% of equity")

    max_open = int(hl_cfg.get("max_open_positions", 1))
    if max_open > 0 and state["open_positions"] >= max_open:
        return HlDecision(False, "max concurrent perp positions reached")
    daily_lim = float(hl_cfg.get("daily_loss_limit_usd", 0) or 0)
    if daily_lim > 0 and state["daily_realized_pnl"] <= -daily_lim:
        return HlDecision(False, "HL daily loss limit reached")

    max_dd = float(hl_cfg.get("max_drawdown_usd", 0) or 0)
    peak = state.get("peak_equity", hl_cfg.get("paper_capital_usd", hl_cfg.get("virtual_capital_usd", 80.0)))
    base_cap = float(hl_cfg.get("paper_capital_usd", hl_cfg.get("virtual_capital_usd", 80.0)))
    if max_dd > 0 and ((peak - state["equity"]) >= max_dd or state["equity"] <= base_cap - max_dd):
        return HlDecision(False, "HL max drawdown breached")

    return HlDecision(True, "ok")
