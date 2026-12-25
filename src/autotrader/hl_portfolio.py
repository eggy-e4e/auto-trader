"""Shared signal, sizing and bracket helpers for per-pair mandates and shadow sleeves.

Pure functions (no network, no Exchange) so live testnet and mainnet-price shadow
sleeves execute the exact same signal math.
"""
import math

from .live_hl_testnet import format_price, format_size, size_position

TF_INTERVAL = {1: "1m", 3: "3m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 120: "2h", 240: "4h"}


def tf_ms(tf_min):
    return int(tf_min) * 60_000


def interval_for(tf_min):
    return TF_INTERVAL.get(int(tf_min), f"{int(tf_min)}m")


def candles_to_tf(raw, tf_min, now_ms):
    """Convert HL candles_snapshot dicts to tf dict using ONLY fully closed bars."""
    span_ms = tf_ms(tf_min)
    closed = [c for c in raw if int(c["t"]) + span_ms <= int(now_ms)]
    closed.sort(key=lambda c: int(c["t"]))
    return {
        "t": [int(c["t"]) for c in closed],
        "o": [float(c["o"]) for c in closed],
        "h": [float(c["h"]) for c in closed],
        "l": [float(c["l"]) for c in closed],
        "c": [float(c["c"]) for c in closed],
        "v": [float(c["v"]) for c in closed],
        "close_t": [int(c["t"]) + span_ms for c in closed],
    }


def stop_frac_at(stop_spec, i, atr_tf, closes, gate_min_stop=30.0):
    floor_bps = max(float(gate_min_stop) + 0.5, float(stop_spec.get("min_bps", float(gate_min_stop) + 0.5)))
    cap_bps = float(stop_spec.get("max_bps", 1500.0))
    mode = stop_spec["mode"]
    if mode == "fixed":
        bps = min(cap_bps, max(floor_bps, float(stop_spec["bps"])))
    elif mode == "atr":
        s = float(stop_spec["mult"]) * atr_tf[i] / closes[i] * 10000.0 if closes[i] > 0 else floor_bps
        bps = min(cap_bps, max(floor_bps, s))
    elif mode == "sigma":
        from .backtest_hl import rolling_sigma_bps
        sig = rolling_sigma_bps(closes, 20)
        bps = min(cap_bps, max(floor_bps, float(stop_spec.get("mult", 2.0)) * sig[i]))
    else:
        raise ValueError(f"unknown stop mode {mode}")
    return bps / 10000.0


def compute_signal_series(tf, kind, params, htf_map=None):
    """Return (dirs, atr_tf) aligned to tf bars. dirs[i] in {-1,0,1} known at close of bar i."""
    from .backtest_hl import atr_series, build_signal, ema_series as _ema

    if kind in ("ema_cross", "donchian", "rsi_mr", "bollinger_mr", "macd_cross"):
        dirs, _, atr = build_signal(tf, kind, params, htf_map)
        return dirs, atr
    if kind == "vol_breakout":
        atr = atr_series(tf["h"], tf["l"], tf["c"], 14)
        nb = int(params["lookback"])
        vlook = int(params.get("vol_lookback", 20))
        vmin = float(params["vol_mult"])
        dirs = [0] * len(tf["c"])
        for i in range(max(nb, vlook, 50) + 3, len(dirs)):
            vmean = sum(tf["v"][i - vlook:i]) / vlook
            if vmean <= 0 or tf["v"][i] < vmin * vmean:
                continue
            hh = max(tf["h"][i - nb:i])
            ll = min(tf["l"][i - nb:i])
            dirs[i] = 1 if tf["c"][i] > hh else (-1 if tf["c"][i] < ll else 0)
        return dirs, atr
    if kind == "ema_state":
        # Always-in-market style trend state: dir = sign(EMA_fast - EMA_slow) when ADX >= min_adx
        atr = atr_series(tf["h"], tf["l"], tf["c"], 14)
        ef = _ema(tf["c"], int(params.get("fast", 12)))
        es = _ema(tf["c"], int(params.get("slow", 48)))
        adx = None
        min_adx = params.get("min_adx")
        if min_adx is not None:
            from .backtest_hl import adx_series
            adx = adx_series(tf["h"], tf["l"], tf["c"], 14)
        dirs = [0] * len(tf["c"])
        warm = max(30, int(params.get("slow", 48)) + 5)
        for i in range(warm, len(dirs)):
            if adx is not None and adx[i] < float(min_adx):
                continue
            dirs[i] = 1 if ef[i] > es[i] else -1
        return dirs, atr
    raise ValueError(f"unsupported signal kind {kind}")


def direction_allows(side_int, direction):
    if side_int == 0:
        return False
    d = direction or "both"
    if d == "long":
        return side_int > 0
    if d == "short":
        return side_int < 0
    return True


def mandate_risk_cfg(hl_cfg, mandate):
    """Merge per-mandate sizing/leverage/risk overrides onto the global testnet cfg.

    Portfolio-level daily loss and slot caps are disabled (0) per user's exposure
    directive; per-position SL distance, isolated margin, leverage-to-liq buffer,
    and a catastrophic drawdown backstop remain enforced.
    """
    m = dict(hl_cfg)
    for k in ("leverage", "max_leverage", "max_margin_per_position_usd", "risk_per_trade_usd",
              "max_risk_per_trade_usd", "min_stop_bps", "min_order_notional_usd", "max_drawdown_usd"):
        mk = "risk_usd" if k == "risk_per_trade_usd" else ("max_margin_usd" if k == "max_margin_per_position_usd" else k)
        if mk in mandate:
            m[k] = float(mandate[mk])
    m["risk_per_trade_usd"] = min(m["risk_per_trade_usd"], m.get("max_risk_per_trade_usd", m["risk_per_trade_usd"]))
    m["paper_capital_usd"] = float(hl_cfg.get("virtual_capital_usd", 80.0))
    m["max_open_positions"] = int(hl_cfg.get("max_open_positions", 0))
    m["daily_loss_limit_usd"] = float(hl_cfg.get("daily_loss_limit_usd", 0) or 0)
    return m


def size_for_mandate(entry_px, stop_frac, lev, hl_cfg, mandate, sz_dec, equity):
    mcfg = mandate_risk_cfg(hl_cfg, mandate)
    return size_position(entry_px, stop_frac, lev, mcfg, sz_dec, equity)


def make_bracket_orders(coin, side, size, sl_px, tp_px, sz_dec, maker_tp=True, tp_offset_limit_px=None):
    """Native exchange reduce-only SL (market trigger) + TP (maker limit trigger by default).

    Returns (orders_list, grouping) ready for aex.bulk_orders(..., grouping='positionTpsl').
    """
    is_buy_close = side == "SELL"
    szi = format_size(size, sz_dec)
    sl_order = {
        "coin": coin, "is_buy": is_buy_close, "sz": szi,
        "limit_px": format_price(sl_px * (1.006 if is_buy_close else 0.994), sz_dec),
        "order_type": {"trigger": {"isMarket": True, "triggerPx": sl_px, "tpsl": "sl"}},
        "reduce_only": True,
    }
    if maker_tp:
        lim = tp_offset_limit_px if tp_offset_limit_px is not None else tp_px
        tp_order = {
            "coin": coin, "is_buy": is_buy_close, "sz": szi,
            "limit_px": format_price(lim, sz_dec),
            "order_type": {"trigger": {"isMarket": False, "triggerPx": tp_px, "tpsl": "tp"}},
            "reduce_only": True,
        }
    else:
        tp_order = {
            "coin": coin, "is_buy": is_buy_close, "sz": szi,
            "limit_px": format_price(tp_px * (1.005 if is_buy_close else 0.995), sz_dec),
            "order_type": {"trigger": {"isMarket": True, "triggerPx": tp_px, "tpsl": "tp"}},
            "reduce_only": True,
        }
    return [sl_order, tp_order], "positionTpsl"


def classify_coin_orders(frontend_orders, coin):
    """Split live exchange orders for coin into SL triggers, TP triggers, and non-trigger entry orders."""
    sls, tps, entries = [], [], []
    for o in frontend_orders or []:
        if o.get("coin") != coin:
            continue
        ot = str(o.get("orderType", ""))
        trig = o.get("triggerPx")
        has_trig = trig is not None and float(trig) > 0 and ("Stop" in ot or "Take Profit" in ot or "Trigger" in ot or o.get("isTrigger"))
        if has_trig and "Stop" in ot:
            sls.append(o)
        elif has_trig and "Take Profit" in ot:
            tps.append(o)
        else:
            entries.append(o)
    return sls, tps, entries


def entry_relative_pcts(entry_px, side, sl_px=None, tp_px=None, liq_px=None):
    """Percentages measured from ENTRY in trade direction: SL/LIQ negative (loss), TP positive (gain)."""
    sgn = 1.0 if side == "BUY" else -1.0
    out = {"sl_pct": None, "tp_pct": None, "liq_pct": None}
    if entry_px and entry_px > 0:
        if sl_px:
            out["sl_pct"] = round(-abs(entry_px - sl_px) / entry_px * 100.0, 3)
        if tp_px:
            out["tp_pct"] = round(abs(tp_px - entry_px) / entry_px * 100.0, 3)
        if liq_px:
            out["liq_pct"] = round(-abs(entry_px - liq_px) / entry_px * 100.0, 2)
    _ = sgn
    return out


def roe_pct_from_entry(entry_px, mark_px, side, lev):
    if not entry_px or entry_px <= 0:
        return 0.0
    raw = (mark_px - entry_px) / entry_px if side == "BUY" else (entry_px - mark_px) / entry_px
    return round(raw * float(lev) * 100.0, 2)


def best_book_prices(info, coin):
    bk = info.l2_snapshot(coin)
    lv = bk.get("levels") or [[], []]
    bid = float(lv[0][0]["px"]) if lv and lv[0] else 0.0
    ask = float(lv[1][0]["px"]) if len(lv) > 1 and lv[1] else 0.0
    spread_bps = ((ask - bid) / ((ask + bid) / 2.0) * 10000.0) if bid > 0 and ask > 0 else 9999.0
    return bid, ask, spread_bps


def pyramid_spec(mandate):
    p = mandate.get("pyramid") or {}
    if not p or not p.get("enabled", True):
        return None
    add_rs = [float(x) for x in p.get("add_r", [0.6, 1.4])]
    raw_mults = [float(x) for x in p.get("add_mult", [1.0, 0.7])]
    add_mults = [(raw_mults[i] if i < len(raw_mults) else raw_mults[-1]) for i in range(len(add_rs))]
    max_adds = min(len(add_rs), int(p.get("max_adds", len(add_rs))))
    return {
        "starter_frac": float(p.get("starter_frac", 0.5)),
        "add_r": add_rs,
        "add_mult": add_mults,
        "max_adds": max_adds,
    }


def pyramid_sl_after_add(side, init_ep, init_r_unit, new_avg_ep, prev_sl, adds_done):
    """Ratchet stop after tranche fill; never loosens SL in trade direction."""
    d = 1.0 if side == "BUY" else -1.0
    if adds_done <= 0:
        return prev_sl
    if adds_done == 1:
        cand = new_avg_ep - d * 0.35 * init_r_unit
        lock1 = init_ep + d * 0.05 * init_r_unit
        cand = max(cand, lock1) if d > 0 else min(cand, lock1)
    else:
        cand = new_avg_ep * (1.0 + d * 0.0008)
    return max(prev_sl, cand) if d > 0 else min(prev_sl, cand)


def maker_touch_price(side, bid, ask, offset_bps, sz_dec):
    if side == "BUY":
        px = bid * (1.0 - float(offset_bps) / 10000.0) if bid > 0 else ask
        return format_price(px, sz_dec)
    px = ask * (1.0 + float(offset_bps) / 10000.0) if ask > 0 else bid
    return format_price(px, sz_dec)
