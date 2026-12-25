import bisect
import math
import random
import statistics
from datetime import datetime, timezone

from .live_hl_testnet import build_brackets, effective_leverage, ema_series, size_position
from .risk.hyperliquid import evaluate_perp_order

SZ_DECIMALS = {"BTC": 5, "ETH": 4, "SOL": 2, "NEAR": 1, "HYPE": 2, "XMR": 2}

MAINNET_COSTS_BPS = {
    "slip_bps": {"BTC": 0.15, "ETH": 0.4, "SOL": 0.15, "NEAR": 0.3, "HYPE": 0.15, "XMR": 0.3},
    "taker_fee_bps": 4.5,
    "maker_fee_bps": 1.5,
    "stop_slip_bps": 1.5,
    "tp_slip_bps": 0.5,
}

STRESS_MAINNET_COSTS_BPS = {
    "slip_bps": {"BTC": 1.0, "ETH": 1.5, "SOL": 1.0, "NEAR": 2.0, "HYPE": 1.5, "XMR": 2.0},
    "taker_fee_bps": 4.5,
    "maker_fee_bps": 1.5,
    "stop_slip_bps": 8.0,
    "tp_slip_bps": 2.0,
}

TESTNET_COSTS_BPS = {
    "slip_bps": {"BTC": 1.2, "ETH": 1.6, "SOL": 3.2, "NEAR": 10.3, "HYPE": 150.0, "XMR": 13.5},
    "taker_fee_bps": 4.5,
    "maker_fee_bps": 1.5,
    "stop_slip_bps": 7.0,
    "tp_slip_bps": 5.0,
}


def resample_1m_to_tf(t_ms, o, h, l, c, v, tf_ms):
    bars = []
    cur_key = None
    agg = None
    for i, t in enumerate(t_ms):
        bkey = (t // tf_ms) * tf_ms
        if bkey != cur_key:
            if agg is not None:
                bars.append(agg)
            cur_key = bkey
            agg = [bkey, o[i], h[i], l[i], c[i], v[i]]
        else:
            if h[i] > agg[2]:
                agg[2] = h[i]
            if l[i] < agg[3]:
                agg[3] = l[i]
            agg[4] = c[i]
            agg[5] += v[i]
    if agg is not None:
        bars.append(agg)
    close_times = [b[0] + tf_ms for b in bars]
    idx_for_1m = [bisect.bisect_right(close_times, t) - 1 for t in t_ms]
    idx_at_close_1m = [bisect.bisect_right(close_times, t + 60000) - 1 for t in t_ms]
    return {
        "t": [b[0] for b in bars],
        "o": [b[1] for b in bars],
        "h": [b[2] for b in bars],
        "l": [b[3] for b in bars],
        "c": [b[4] for b in bars],
        "v": [b[5] for b in bars],
        "close_t": close_times,
        "idx_for_1m": idx_for_1m,
        "idx_at_close_1m": idx_at_close_1m,
        "tf_ms": tf_ms,
    }





def map_tf_signals_to_1m(t_1m, tf, dirs, sfr, atr):  # canonical 1m mapping
    n_1m = len(t_1m)
    dirs_1m = [0] * n_1m
    sfr_1m = [0.0] * n_1m
    ref_1m = [0.0] * n_1m
    sigct_1m = [0] * n_1m
    flip_1m = [0] * n_1m
    atr_1m = [0.0] * n_1m
    close_times = tf["close_t"]
    for k, t in enumerate(t_1m):
        j = tf["idx_for_1m"][k]
        if j >= 0:
            atr_1m[k] = atr[j]
            if t - close_times[j] < 60000:
                dirs_1m[k] = dirs[j]
                sfr_1m[k] = sfr[j]
                ref_1m[k] = tf["c"][j]
                sigct_1m[k] = close_times[j]
        jc = tf["idx_at_close_1m"][k]
        if jc >= 0:
            flip_1m[k] = dirs[jc]
    return {
        "dirs": dirs_1m, "sfr": sfr_1m, "ref": ref_1m,
        "sigct": sigct_1m, "flip": flip_1m, "atr": atr_1m,
    }


def atr_series(highs, lows, closes, period=14):
    n = len(closes)
    out = [0.0] * n
    atr = 0.0
    tr_hist = []
    for i in range(n):
        if i == 0:
            tr = highs[i] - lows[i]
        else:
            tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        if i < period - 1:
            tr_hist.append(tr)
            atr = sum(tr_hist) / len(tr_hist)
        elif i == period - 1:
            atr = (sum(tr_hist) + tr) / period
            tr_hist = []
        else:
            atr = (atr * (period - 1) + tr) / period
        out[i] = atr
    return out


def rsi_series(closes, period=14):
    n = len(closes)
    out = [50.0] * n
    avg_g = 0.0
    avg_l = 0.0
    for i in range(1, n):
        ch = closes[i] - closes[i - 1]
        g = ch if ch > 0 else 0.0
        l = -ch if ch < 0 else 0.0
        if i <= period:
            avg_g += g / period
            avg_l += l / period
        else:
            avg_g = (avg_g * (period - 1) + g) / period
            avg_l = (avg_l * (period - 1) + l) / period
        out[i] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    return out


def zscore_series(closes, period=20):
    out = [0.0] * len(closes)
    s = ss = 0.0
    for i, x in enumerate(closes):
        s += x
        ss += x * x
        if i >= period:
            old = closes[i - period]
            s -= old
            ss -= old * old
        if i >= period - 1:
            m = s / period
            var = ss / period - m * m
            sd = math.sqrt(var if var > 0 else 0.0)
            out[i] = (x - m) / sd if sd > 0 else 0.0
    return out


def adx_series(highs, lows, closes, period=14):
    n = len(closes)
    out = [0.0] * n
    tr_s = pdm_s = ndm_s = adx = 0.0
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        pdm = up if (up > dn and up > 0) else 0.0
        ndm = dn if (dn > up and dn > 0) else 0.0
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        if i <= period:
            tr_s += tr
            pdm_s += pdm
            ndm_s += ndm
            if i == period:
                adx = 100.0 * abs(pdm_s - ndm_s) / (pdm_s + ndm_s) if (pdm_s + ndm_s) > 0 else 0.0
        else:
            tr_s = tr_s - tr_s / period + tr
            pdm_s = pdm_s - pdm_s / period + pdm
            ndm_s = ndm_s - ndm_s / period + ndm
            dx = 100.0 * abs(pdm_s - ndm_s) / (pdm_s + ndm_s) if (pdm_s + ndm_s) > 0 else 0.0
            adx = (adx * (period - 1) + dx) / period
        out[i] = adx
    return out


def rolling_sigma_bps(closes, period=20):
    out = [0.0] * len(closes)
    rets = []
    s = 0.0
    ss = 0.0
    for i in range(len(closes)):
        r = math.log(closes[i] / closes[i - 1]) if i > 0 and closes[i - 1] > 0 else 0.0
        rets.append(r)
        s += r
        ss += r * r
        if len(rets) > period:
            old = rets.pop(0)
            s -= old
            ss -= old * old
        if len(rets) > 1:
            m = s / len(rets)
            var = max(0.0, ss / len(rets) - m * m)
            out[i] = math.sqrt(var) * 10000.0
    return out


def map_htf_to_tf(tf_close_t, htf_close_t, htf_closes, span):
    ema = ema_series(htf_closes, span)
    ema_out = []
    close_out = []
    for ct in tf_close_t:
        j = bisect.bisect_right(htf_close_t, ct) - 1
        if j >= 0:
            ema_out.append(ema[j])
            close_out.append(htf_closes[j])
        else:
            ema_out.append(None)
            close_out.append(None)
    return list(zip(ema_out, close_out))


def build_signal(tf, kind, params, htf_trend_map=None):
    """Return (dirs, stop_fracs, atr) per tf bar.

    dirs[i] in {-1, 0, 1} evaluated at close of tf bar i (known at tf['close_t'][i]).
    htf_trend_map: dict {span: [(ema, htf_close) per tf bar]} precomputed via map_htf_to_tf.
    """
    closes, highs, lows = tf["c"], tf["h"], tf["l"]
    n = len(closes)
    dirs = [0] * n
    sfr = [0.0] * n
    atr = atr_series(highs, lows, closes, params.get("atr_period", 14))
    min_stop_bps = float(params.get("min_stop_bps", 30.0))
    max_stop_bps = float(params.get("max_stop_bps", 1500.0))
    fixed_stop_bps = params.get("fixed_stop_bps")
    stop_atr_mult = float(params.get("stop_atr_mult", 2.0))
    stop_mode = params.get("stop_mode", "fixed")
    sigma_bps = rolling_sigma_bps(closes, 20) if stop_mode == "sigma" else None

    def stop_bps_at(i):
        if stop_mode == "fixed":
            s = fixed_stop_bps if fixed_stop_bps is not None else min_stop_bps
        elif stop_mode == "atr":
            s = stop_atr_mult * atr[i] / closes[i] * 10000.0 if closes[i] > 0 else min_stop_bps
        else:
            s = 2.0 * sigma_bps[i]
        return min(max_stop_bps, max(min_stop_bps, s))

    need_adx = params.get("min_adx") is not None or params.get("max_adx") is not None
    adx = adx_series(highs, lows, closes, 14) if need_adx else None
    trend_span = params.get("trend_span")
    trend_pairs = (htf_trend_map or {}).get(trend_span) if trend_span else None

    def passes(i, side):
        if trend_pairs is not None:
            e, hc = trend_pairs[i]
            if e is not None and hc is not None:
                if side == 1 and hc <= e:
                    return False
                if side == -1 and hc >= e:
                    return False
        if adx is not None:
            if params.get("min_adx") is not None and adx[i] < params["min_adx"]:
                return False
            if params.get("max_adx") is not None and adx[i] > params["max_adx"]:
                return False
        return True

    warm = max(20, params.get("slow", 50), params.get("lookback", 20), params.get("z_period", 20)) + 3

    if kind == "ema_cross":
        ef = ema_series(closes, params["fast"])
        es = ema_series(closes, params["slow"])
        for i in range(max(warm, params["slow"] + 2), n):
            side = 1 if (ef[i] > es[i] and ef[i - 1] <= es[i - 1]) else (-1 if (ef[i] < es[i] and ef[i - 1] >= es[i - 1]) else 0)
            if side and passes(i, side):
                dirs[i] = side
                sfr[i] = stop_bps_at(i) / 10000.0
    elif kind == "donchian":
        nb = params["lookback"]
        for i in range(max(warm, nb + 2), n):
            hh = max(highs[i - nb:i])
            ll = min(lows[i - nb:i])
            side = 1 if closes[i] > hh else (-1 if closes[i] < ll else 0)
            if side and passes(i, side):
                dirs[i] = side
                sfr[i] = stop_bps_at(i) / 10000.0
    elif kind == "rsi_mr":
        rsi = rsi_series(closes, params.get("rsi_period", 7))
        lo_th = params.get("rsi_low", 20.0)
        hi_th = params.get("rsi_high", 80.0)
        for i in range(warm, n):
            side = 1 if (rsi[i - 1] <= lo_th and rsi[i] > lo_th) else (-1 if (rsi[i - 1] >= hi_th and rsi[i] < hi_th) else 0)
            if side and passes(i, side):
                dirs[i] = side
                sfr[i] = stop_bps_at(i) / 10000.0
    elif kind == "bollinger_mr":
        z = zscore_series(closes, params.get("z_period", 20))
        zin = params.get("z_entry", 2.0)
        for i in range(warm, n):
            side = 1 if (z[i - 1] <= -zin and z[i] > -zin) else (-1 if (z[i - 1] >= zin and z[i] < zin) else 0)
            if side and passes(i, side):
                dirs[i] = side
                sfr[i] = stop_bps_at(i) / 10000.0
    elif kind == "macd_cross":
        ef = ema_series(closes, params.get("fast", 12))
        es = ema_series(closes, params.get("slow", 26))
        macd = [a - b for a, b in zip(ef, es)]
        sig = ema_series(macd, params.get("sig_span", 9))
        for i in range(warm + params.get("sig_span", 9), n):
            side = 1 if (macd[i] > sig[i] and macd[i - 1] <= sig[i - 1]) else (-1 if (macd[i] < sig[i] and macd[i - 1] >= sig[i - 1]) else 0)
            if side and passes(i, side):
                dirs[i] = side
                sfr[i] = stop_bps_at(i) / 10000.0
    elif kind == "vol_breakout":
        vols = tf["v"]
        vlook = int(params.get("vol_lookback", 20))
        vmin = float(params.get("vol_mult", 2.0))
        nb = int(params["lookback"])
        for i in range(max(warm, nb, vlook, 50) + 3, n):
            vmean = sum(vols[i - vlook:i]) / vlook if vlook > 0 else 0.0
            if vmean <= 0 or vols[i] < vmin * vmean:
                continue
            hh = max(highs[i - nb:i])
            ll = min(lows[i - nb:i])
            side = 1 if closes[i] > hh else (-1 if closes[i] < ll else 0)
            if side and passes(i, side):
                dirs[i] = side
                sfr[i] = stop_bps_at(i) / 10000.0
    else:
        raise ValueError(f"unsupported signal kind {kind}")
    return dirs, sfr, atr


def make_clusters(clusters):
    return [set(m) for m in (clusters or {}).values()]


def default_port_cfg():
    return {
        "virtual_capital_usd": 80.0,
        "paper_capital_usd": 80.0,
        "risk_per_trade_usd": 1.2,
        "max_risk_per_trade_usd": 1.6,
        "max_margin_per_position_usd": 20.0,
        "min_order_notional_usd": 10.0,
        "leverage": 5.0,
        "max_leverage": 10.0,
        "min_stop_bps": 30.0,
        "margin_mode": "isolated",
        "max_open_positions": 2,
        "cluster_max_positions": 1,
        "correlation_clusters": {"l1_majors": ["BTC", "ETH", "SOL", "NEAR"], "idiosyncratic": ["HYPE", "XMR"]},
        "daily_loss_limit_usd": 4.0,
        "max_drawdown_usd": 24.0,
        "cooldown_minutes": 10.0,
    }


_TL_CACHE = {}


def _timeline_meta(t_ms):
    key = (t_ms[0], t_ms[-1], len(t_ms))
    hit = _TL_CACHE.get(key)
    if hit is None:
        day_names = []
        day_index = []
        hour_flags = [t % 3_600_000 == 0 for t in t_ms]
        prev_dk = None
        for t in t_ms:
            dk = t // 86_400_000
            if dk != prev_dk:
                prev_dk = dk
                day_names.append(datetime.fromtimestamp(dk * 86400, tz=timezone.utc).strftime("%Y-%m-%d"))
            day_index.append(len(day_names) - 1)
        hit = (day_index, hour_flags, day_names)
        _TL_CACHE[key] = hit
    return hit


def run_portfolio_backtest(coins_data, dirs_by_1m, stopfrac_by_1m, ref_by_1m, atr_by_1m, cost_model, port_cfg,
                           exit_cfg=None, start_idx=0, end_idx=None, entry_mode="taker", coin_max_lev=None,
                           maker_offset_bps=1.0, flip_dirs_by_1m=None, sigct_by_1m=None, max_entries_per_bar=2,
                           events_override=None):
    """Backtest on a shared 1m timeline. All *_by_1m arrays map 1m index k -> value actionable AT open of bar k.

    dirs_by_1m[coin][k] is nonzero ONLY on the first 1m bar at/after the signal bar close (1 signal per candle).
    stopfrac_by_1m[coin][k], ref_by_1m[coin][k], atr_by_1m[coin][k] aligned on 1m indices (valid where dirs != 0 or for ATR).
    """
    exit_cfg = exit_cfg or {}
    tp_rr = float(exit_cfg.get("tp_rr", 2.0))
    exit_flip = bool(exit_cfg.get("exit_on_signal_flip", False))
    time_stop = int(exit_cfg.get("time_stop_1m_bars", 0) or 0)
    trail_mult = float(exit_cfg.get("trailing_atr_mult", 0.0) or 0.0)
    direction_filter = exit_cfg.get("direction", "both")
    maker_tp = bool(exit_cfg.get("maker_tp", False))

    cap = float(port_cfg["virtual_capital_usd"])
    taker_fee = cost_model["taker_fee_bps"] / 10000.0
    maker_fee = cost_model.get("maker_fee_bps", 1.5) / 10000.0
    entry_fee_rate = maker_fee if entry_mode == "maker" else taker_fee
    slip_map = cost_model["slip_bps"]
    stop_slip = cost_model.get("stop_slip_bps", 1.5) / 10000.0
    tp_slip = cost_model.get("tp_slip_bps", 0.5) / 10000.0
    ioc_cap_bps = cost_model.get("ioc_cap_bps", 40.0) / 10000.0

    first_cd = coins_data[next(iter(coins_data))]
    t_ms = first_cd["t"]
    n = min(len(t_ms), end_idx) if end_idx is not None else len(t_ms)
    watch = port_cfg.get("watch_coins")
    coins = [c for c in coins_data.keys() if watch is None or c in watch]
    day_index, hour_flags, day_names = _timeline_meta(t_ms)
    clusters = make_clusters(port_cfg.get("correlation_clusters"))
    max_open = int(port_cfg.get("max_open_positions", 2))
    cluster_max = int(port_cfg.get("cluster_max_positions", 1))
    cooldown_ms = int(float(port_cfg.get("cooldown_minutes", 10)) * 60000)
    daily_limit = float(port_cfg.get("daily_loss_limit_usd", 4.0))
    max_dd = float(port_cfg.get("max_drawdown_usd", 24.0))
    sdec_map = SZ_DECIMALS

    cash_flow = 0.0
    day_closed_pnl = 0.0
    peak_eq = cap
    max_dd_seen = 0.0
    positions = {}
    if events_override is not None:
        events_by_k = events_override
    else:
        events_by_k = [None] * n
        for c in coins:
            dl = dirs_by_1m[c]
            sl = stopfrac_by_1m[c]
            rl = ref_by_1m[c]
            cl = sigct_by_1m[c] if sigct_by_1m is not None else None
            for k in filter(dl.__getitem__, range(start_idx, n)):
                ev = (c, dl[k], sl[k], rl[k], (cl[k] if cl is not None else t_ms[k]))
                if events_by_k[k] is None:
                    events_by_k[k] = [ev]
                else:
                    events_by_k[k].append(ev)
    cooldown_until = {c: 0 for c in coins}
    consumed_sig_t = {c: 0 for c in coins}
    cur_day = None
    lockout_day = None
    halted_dd = False
    trades = []
    daily_pnl_by_day = {}
    equity_curve = []
    pending_exits = {}
    zero_arr = [0.0] * n
    funnel = {"signals": 0, "opened": 0, "risk_gate_reject": 0, "slot_or_cluster": 0, "cooldown": 0, "lockout": 0, "ioc_miss": 0, "maker_no_fill": 0}

    def cluster_ok(coin):
        if len(positions) >= max_open:
            return False
        for grp in clusters:
            if coin in grp and sum(1 for c in positions if c in grp) >= cluster_max:
                return False
        return True

    def close_position(coin, k, raw_px, reason, slip_rate):
        nonlocal cash_flow, day_closed_pnl
        pos = positions.pop(coin)
        sgn = pos["sgn"]
        if reason == "take_profit" and maker_tp:
            fill_px = raw_px
            exit_fee = pos["size"] * fill_px * maker_fee
        else:
            fill_px = raw_px * (1 - sgn * slip_rate)
            exit_fee = pos["size"] * fill_px * taker_fee
        gross_px_pnl = pos["size"] * (fill_px - pos["entry_px"]) * sgn
        pnl = gross_px_pnl - pos["entry_fee"] - exit_fee - pos["funding_paid"]
        cash_flow += gross_px_pnl - exit_fee
        day_closed_pnl += pnl
        dk = day_names[cur_day]
        daily_pnl_by_day[dk] = daily_pnl_by_day.get(dk, 0.0) + pnl
        cooldown_until[coin] = t_ms[k] + cooldown_ms
        trades.append({
            "coin": coin, "side": pos["side"], "size": pos["size"],
            "entry_px": round(pos["entry_px"], 8), "exit_px": round(fill_px, 8),
            "sl_price": round(pos["sl"], 8), "tp_price": round(pos["tp"], 8),
            "open_t": pos["open_t"], "close_t": t_ms[k],
            "hold_min": round((t_ms[k] - pos["open_t"]) / 60000.0, 2),
            "pnl": round(pnl, 6), "gross_pnl": round(gross_px_pnl, 6),
            "fees": round(pos["entry_fee"] + exit_fee, 6), "funding": round(pos["funding_paid"], 6),
            "notional": round(pos["notional"], 4), "reason": reason,
            "stop_bps": round(pos["stop_frac"] * 10000.0, 3),
        })

    for k in range(start_idx, n):
        t = t_ms[k]
        di = day_index[k]
        if di != cur_day:
            cur_day = di
            daily_pnl_by_day.setdefault(day_names[di], 0.0)
            day_closed_pnl = 0.0
        trades_len_before = len(trades)

        if positions and hour_flags[k]:
            for coin, pos in positions.items():
                fmap = coins_data[coin].get("funding_map")
                if fmap:
                    rate = fmap.get(t)
                    if rate is not None:
                        pay = pos["sgn"] * rate * pos["size"] * pos["entry_px"]
                        pos["funding_paid"] += pay
                        cash_flow -= pay

        if pending_exits:
            for coin in list(pending_exits.keys()):
                if coin in positions:
                    close_position(coin, k, coins_data[coin]["o"][k], pending_exits[coin], slip_map.get(coin, 0.5) / 10000.0)
                pending_exits.pop(coin, None)

        # New entries at bar k OPEN (signals closed at or before t)
        lockout_active = halted_dd or (lockout_day == cur_day) or (daily_limit > 0 and day_closed_pnl <= -daily_limit)
        evs = events_by_k[k]
        if evs is not None and not lockout_active:
            entries_this_bar = 0
            for coin, d, stop_frac_ev, ref_ev, sct in evs:
                if entries_this_bar >= max_entries_per_bar:
                    break
                if consumed_sig_t[coin] >= sct:
                    continue
                if coin in positions:
                    funnel["slot_or_cluster"] += 1
                    continue
                funnel["signals"] += 1
                if (direction_filter == "long" and d < 0) or (direction_filter == "short" and d > 0):
                    continue
                if lockout_day == cur_day or (daily_limit > 0 and day_closed_pnl <= -daily_limit):
                    funnel["lockout"] += 1
                    break
                if t < cooldown_until[coin]:
                    funnel["cooldown"] += 1
                    continue
                if not cluster_ok(coin):
                    funnel["slot_or_cluster"] += 1
                    continue

                cd = coins_data[coin]
                bo = cd["o"][k]
                sgn = 1 if d > 0 else -1
                side_str = "BUY" if sgn > 0 else "SELL"
                sdec = sdec_map.get(coin, 2)
                stop_frac = stop_frac_ev
                ref = ref_ev or bo
                max_lev_c = (coin_max_lev or {}).get(coin, 40)
                lev = float(effective_leverage(port_cfg["leverage"], port_cfg["max_leverage"], max_lev_c))

                if entry_mode == "maker":
                    off = maker_offset_bps / 10000.0
                    limit_px = bo * (1 - off) if sgn > 0 else bo * (1 + off)
                    # Must trade strictly through limit to model adverse-selection / touch uncertainty
                    pen = 0.5 / 10000.0
                    filled = (cd["l"][k] <= limit_px * (1 - pen)) if sgn > 0 else (cd["h"][k] >= limit_px * (1 + pen))
                    if not filled:
                        funnel["maker_no_fill"] += 1
                        continue
                    entry_fill = limit_px
                else:
                    slip = slip_map.get(coin, 0.5) / 10000.0
                    raw_fill = bo * (1 + sgn * slip)
                    lim = ref * (1 + ioc_cap_bps) if sgn > 0 else ref * (1 - ioc_cap_bps)
                    if (sgn > 0 and bo > lim) or (sgn < 0 and bo < lim):
                        funnel["ioc_miss"] += 1
                        continue
                    entry_fill = min(raw_fill, lim) if sgn > 0 else max(raw_fill, lim)

                eq_est = cap + cash_flow + sum(
                    p["size"] * (coins_data[c]["c"][k - 1] - p["entry_px"]) * p["sgn"] for c, p in positions.items() if k > 0
                )
                size, notional, margin, risk_usd = size_position(ref, stop_frac, lev, port_cfg, sdec, eq_est)
                sl_chk, _ = build_brackets(entry_fill, side_str, stop_frac, tp_rr, sdec)
                order = {"side": side_str, "price": entry_fill, "size": size, "sl_price": sl_chk, "leverage": lev, "margin_mode": "isolated"}
                st_risk = {"equity": eq_est, "peak_equity": max(peak_eq, eq_est), "open_positions": len(positions), "daily_realized_pnl": day_closed_pnl}
                consumed_sig_t[coin] = sct
                dec = evaluate_perp_order(order, st_risk, port_cfg, halted=False)
                if not dec.ok or size <= 0:
                    funnel["risk_gate_reject"] += 1
                    continue

                entry_fee = size * entry_fill * entry_fee_rate
                cash_flow -= entry_fee
                sl_px, tp_px = build_brackets(entry_fill, side_str, stop_frac, tp_rr, sdec)
                positions[coin] = {
                    "side": side_str, "sgn": sgn, "size": size, "entry_px": entry_fill,
                    "sl": sl_px, "tp": tp_px, "leverage": lev, "margin": margin, "notional": size * entry_fill,
                    "entry_fee": entry_fee, "funding_paid": 0.0, "open_t": t, "open_bar": k, "stop_frac": stop_frac,
                }
                funnel["opened"] += 1
                entries_this_bar += 1

        # Intrabar SL / TP on bar k (includes positions opened at bar k open; SL-first on tie)
        for coin in (list(positions.keys()) if positions else ()):
            pos = positions[coin]
            cd = coins_data[coin]
            bo, bh, bl = cd["o"][k], cd["h"][k], cd["l"][k]
            sl, tp = pos["sl"], pos["tp"]
            s_exit_slip = stop_slip
            t_exit_slip = tp_slip
            if pos["side"] == "BUY":
                if bl <= sl:
                    raw = sl if pos["open_bar"] == k else min(bo, sl)
                    close_position(coin, k, raw, "stop_loss", s_exit_slip)
                elif bh >= tp:
                    close_position(coin, k, tp, "take_profit", t_exit_slip)
            else:
                if bh >= sl:
                    raw = sl if pos["open_bar"] == k else max(bo, sl)
                    close_position(coin, k, raw, "stop_loss", s_exit_slip)
                elif bl <= tp:
                    close_position(coin, k, tp, "take_profit", t_exit_slip)

        closed_this_bar = len(trades) != trades_len_before
        if positions or closed_this_bar or (k - start_idx) % 60 == 0:
            upnl = 0.0
            for coin, pos in positions.items():
                cm = coins_data[coin]["c"][k]
                upnl += pos["size"] * (cm - pos["entry_px"]) * pos["sgn"]
            eq_close = cap + cash_flow + upnl
            if eq_close > peak_eq:
                peak_eq = eq_close
            dd_now = peak_eq - eq_close
            if dd_now > max_dd_seen:
                max_dd_seen = dd_now
            if (k - start_idx) % 60 == 0:
                equity_curve.append((t, round(eq_close, 4)))
        else:
            dd_now = peak_eq - (cap + cash_flow)

        if not halted_dd and max_dd > 0 and dd_now >= max_dd:
            halted_dd = True
            for coin in list(positions.keys()):
                close_position(coin, k, coins_data[coin]["c"][k], "max_drawdown_halt", stop_slip)
            pending_exits.clear()

        if daily_limit > 0 and day_closed_pnl <= -daily_limit and lockout_day != cur_day:
            lockout_day = cur_day
            for coin in list(positions.keys()):
                close_position(coin, k, coins_data[coin]["c"][k], "daily_loss_flat", stop_slip)
            pending_exits.clear()

        if positions and not halted_dd:
            for coin, pos in positions.items():
                held_min = (t - pos["open_t"]) / 60000.0
                if exit_flip and flip_dirs_by_1m is not None:
                    d_now = flip_dirs_by_1m[coin][k]
                    if (pos["side"] == "BUY" and d_now < 0) or (pos["side"] == "SELL" and d_now > 0):
                        pending_exits[coin] = "signal_flip"
                if time_stop > 0 and held_min >= time_stop and (t - pos["open_t"]) >= time_stop * 60000:
                    pending_exits[coin] = "time_stop"
                if trail_mult > 0:
                    a = (atr_by_1m.get(coin) or zero_arr)[k]
                    if a and a > 0:
                        cm = coins_data[coin]["c"][k]
                        if pos["side"] == "BUY":
                            new_sl = cm - trail_mult * a
                            if new_sl > pos["sl"]:
                                pos["sl"] = new_sl
                        else:
                            new_sl = cm + trail_mult * a
                            if new_sl < pos["sl"]:
                                pos["sl"] = new_sl

    for coin in list(positions.keys()):
        close_position(coin, n - 1, coins_data[coin]["c"][n - 1], "end_of_test", stop_slip)

    final_eq = cap + cash_flow
    curve = [(t_ms[start_idx], cap)] + equity_curve + [(t_ms[n - 1], round(final_eq, 4))]
    # Exact running max drawdown from full equity curve points plus peak tracking
    run_peak = cap
    curve_dd = 0.0
    for _, ev in curve:
        run_peak = max(run_peak, ev)
        curve_dd = max(curve_dd, run_peak - ev)
    return trades, {
        "halted_dd": halted_dd,
        "dd_halts": 1 if halted_dd else 0,
        "daily_lockouts": len({d for d, v in daily_pnl_by_day.items() if v <= -daily_limit and daily_limit > 0}),
        "final_equity": round(final_eq, 4),
        "peak_equity": round(peak_eq, 4),
        "max_dd_observed": round(max(max_dd_seen, curve_dd), 4),
        "equity_curve": curve,
        "daily_pnl_by_day": daily_pnl_by_day,
        "funnel": funnel,
    }


def summarize_trades(trades, meta=None, port_cap=80.0):
    meta = meta or {}
    pnls = [t["pnl"] for t in trades]
    n_tr = len(pnls)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_w = sum(wins)
    gross_l = -sum(losses)
    fees = sum(t["fees"] for t in trades)
    funding = sum(t.get("funding", 0.0) for t in trades)
    notional_sum = sum(t["notional"] for t in trades) or 1.0
    # Max DD on closed-trade equity curve
    eq = port_cap
    pk = eq
    max_cdd = 0.0
    for p in pnls:
        eq += p
        pk = max(pk, eq)
        max_cdd = max(max_cdd, pk - eq)
    day_pnls = list(meta.get("daily_pnl_by_day", {}).values())
    daily_sharpe = None
    if len(day_pnls) > 5:
        sd = statistics.pstdev(day_pnls)
        if sd > 0:
            daily_sharpe = round(statistics.mean(day_pnls) / sd * math.sqrt(365), 3)
    return {
        "n": n_tr,
        "wins": len(wins),
        "win_rate": round(len(wins) / n_tr * 100, 2) if n_tr else None,
        "avg_win": round(gross_w / len(wins), 4) if wins else 0.0,
        "avg_loss": round(-gross_l / len(losses), 4) if losses else 0.0,
        "pnl": round(sum(pnls), 4),
        "gross_pnl": round(sum(t["gross_pnl"] for t in trades), 4),
        "fees": round(fees, 4),
        "funding": round(funding, 4),
        "pf": round(gross_w / gross_l, 3) if gross_l > 0 else (999.0 if gross_w > 0 else 0.0),
        "exp_per_trade": round(statistics.mean(pnls), 5) if pnls else 0.0,
        "trade_std": round(statistics.pstdev(pnls), 5) if n_tr > 1 else 0.0,
        "t_stat": round(statistics.mean(pnls) / (statistics.pstdev(pnls) / math.sqrt(n_tr)), 3) if n_tr > 2 and statistics.pstdev(pnls) > 0 else 0.0,
        "exp_bps_notional": round(sum(pnls) / notional_sum * 10000.0, 3) if n_tr else 0.0,
        "avg_hold_min": round(statistics.mean([t["hold_min"] for t in trades]), 2) if trades else 0.0,
        "max_dd_closed": round(max_cdd, 4),
        "max_dd": meta.get("max_dd_observed", round(max_cdd, 4)),
        "daily_lockouts": meta.get("daily_lockouts", 0),
        "halted_dd": meta.get("halted_dd", False),
        "final_equity": meta.get("final_equity", round(port_cap + sum(pnls), 4)),
        "daily_sharpe": daily_sharpe,
        "funnel": meta.get("funnel"),
        "by_reason": _group_pnl(trades, "reason"),
        "by_coin": _group_pnl(trades, "coin"),
    }


def _group_pnl(trades, key):
    out = {}
    for t in trades:
        k = t[key]
        d = out.setdefault(k, {"n": 0, "pnl": 0.0, "wins": 0})
        d["n"] += 1
        d["pnl"] = round(d["pnl"] + t["pnl"], 4)
        if t["pnl"] > 0:
            d["wins"] += 1
    return out


def deflated_sharpe(daily_pnls, trial_sr_var, n_trials):
    """Bailey & Lopez de Prado Deflated Sharpe Ratio on daily PnL series (non-annualized SR)."""
    nd = statistics.NormalDist()
    t_len = len(daily_pnls)
    if t_len < 10 or n_trials < 1:
        return {"dsr": None}
    m = statistics.mean(daily_pnls)
    sd = statistics.pstdev(daily_pnls)
    if sd <= 0:
        return {"dsr": 0.0, "sr_daily": 0.0}
    sr = m / sd
    s2 = sr * sr
    # skewness and non-excess kurtosis
    skew = sum(((x - m) / sd) ** 3 for x in daily_pnls) / t_len
    kurt = sum(((x - m) / sd) ** 4 for x in daily_pnls) / t_len
    euler_g = 0.5772156649
    n_trials = max(2, int(n_trials))
    sr0 = math.sqrt(max(0.0, trial_sr_var)) * ((1 - euler_g) * nd.inv_cdf(1 - 1.0 / n_trials) + euler_g * nd.inv_cdf(1 - 1.0 / (n_trials * math.e)))
    denom = max(1e-9, math.sqrt(max(1e-9, 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * s2)))
    psr = nd.cdf((sr - sr0) * math.sqrt(t_len - 1) / denom)
    return {
        "sr_daily": round(sr, 4), "sr_ann": round(sr * math.sqrt(365), 3),
        "sr0_benchmark_daily": round(sr0, 4), "dsr": round(psr, 4), "days": t_len,
        "skew": round(skew, 3), "kurt": round(kurt, 3),
    }


_IDX_BY_CLOSE_CACHE = {}


def forward_return_curve(cd, signal_times_dirs, horizons_min):
    """signal_times_dirs: list of (signal_close_t_ms, dir +/-1) known at signal_close_t_ms.
    Entry reference price = close of 1m bar [t-60s, t) i.e. index where t_arr[k] + 60000 == signal_close_t_ms.
    Forward price at horizon h = close of 1m bar ending at signal_close_t_ms + h*60_000.
    """
    t_arr = cd["t"]
    c_arr = cd["c"]
    ck = (t_arr[0], t_arr[-1], len(t_arr))
    idx_by_close = _IDX_BY_CLOSE_CACHE.get(ck)
    if idx_by_close is None:
        idx_by_close = {t + 60000: i for i, t in enumerate(t_arr)}
        _IDX_BY_CLOSE_CACHE[ck] = idx_by_close
    out = {}
    for h in horizons_min:
        rets = []
        for ct, d in signal_times_dirs:
            i0 = idx_by_close.get(ct)
            i1 = idx_by_close.get(ct + h * 60000)
            if i0 is None or i1 is None or i1 >= len(c_arr):
                continue
            r = math.log(c_arr[i1] / c_arr[i0]) * d * 10000.0
            rets.append(r)
        if len(rets) >= 5:
            mean_r = statistics.mean(rets)
            sd = statistics.pstdev(rets)
            tstat = mean_r / (sd / math.sqrt(len(rets))) if sd > 0 else 0.0
            win = sum(1 for r in rets if r > 0) / len(rets)
            out[h] = {
                "n": len(rets), "mean_bps": round(mean_r, 3), "t_stat": round(tstat, 3),
                "win_pct": round(win * 100, 2), "net_of_9bp_taker_bps": round(mean_r - 9.0, 3),
            }
    return out


def monte_carlo_bootstrap(trades, n_sims=10000, seed=42, block=1, port_cap=80.0, max_dd_limit=24.0):
    pnls = [t["pnl"] for t in trades]
    if not pnls:
        return {"error": "no trades"}
    rng = random.Random(seed)
    n = len(pnls)
    finals = []
    dds = []
    dd_breach = 0
    neg = 0
    blk = max(1, int(block))
    n_blocks = max(1, math.ceil(n / blk))
    for _ in range(n_sims):
        sample = []
        while len(sample) < n:
            start = rng.randrange(0, n)
            sample.extend(pnls[(start + j) % n] for j in range(blk))
        sample = sample[:n]
        eq = port_cap
        pk = eq
        mdd = 0.0
        for p in sample:
            eq += p
            if eq > pk:
                pk = eq
            if pk - eq > mdd:
                mdd = pk - eq
        tot = sum(sample)
        finals.append(tot)
        dds.append(mdd)
        if tot < 0:
            neg += 1
        if mdd >= max_dd_limit:
            dd_breach += 1
    finals.sort()
    dds.sort()

    def pct(arr, q):
        return round(arr[min(len(arr) - 1, int(q * len(arr)))], 3)

    # t-stat on iid approximation
    m = statistics.mean(pnls)
    sd = statistics.pstdev(pnls) if n > 1 else 0.0
    t_stat = (m / (sd / math.sqrt(n))) if sd > 0 and n > 1 else 0.0
    return {
        "block": blk, "sims": n_sims,
        "pnl_p5": pct(finals, 0.05), "pnl_p50": pct(finals, 0.50), "pnl_p95": pct(finals, 0.95),
        "dd_p50": pct(dds, 0.50), "dd_p95": pct(dds, 0.95),
        "prob_loss": round(neg / n_sims, 4), "prob_dd_breach": round(dd_breach / n_sims, 4),
        "t_stat": round(t_stat, 3),
    }
