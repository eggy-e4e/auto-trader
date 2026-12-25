"""Wave 2 edge hunt: 4h/1h low-churn trend, volume breakouts, cross-sectional momentum, funding tilts + execution matrix."""
import argparse
import bisect
import gzip
import hashlib
import json
import math
import multiprocessing as mp
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import hl_quant_common as QC
from autotrader.backtest_hl import (
    MAINNET_COSTS_BPS,
    build_signal,
    default_port_cfg,
    map_htf_to_tf,
    rolling_sigma_bps,
    run_portfolio_backtest,
    summarize_trades,
)

EXEC_MODES = {
    "T/T": {"entry_mode": "taker", "maker_offset_bps": 1.0, "maker_tp": False},
    "M/T": {"entry_mode": "maker", "maker_offset_bps": 1.0, "maker_tp": False},
    "T/MT": {"entry_mode": "taker", "maker_offset_bps": 1.0, "maker_tp": True},
    "M/MT": {"entry_mode": "maker", "maker_offset_bps": 1.0, "maker_tp": True},
    "M0/MT": {"entry_mode": "maker", "maker_offset_bps": 0.0, "maker_tp": True},
}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def htf_pairs(coin, tf_close_t, ts):
    htf_tf_ms, span = QC.HTF_TRENDS[ts]
    htf = QC.G["TF"].get((coin, htf_tf_ms))
    if htf is None:
        cd = QC.G["CD"][coin]
        from autotrader.backtest_hl import resample_1m_to_tf
        htf = resample_1m_to_tf(cd["t"], cd["o"], cd["h"], cd["l"], cd["c"], cd["v"], htf_tf_ms)
        QC.G["TF"][(coin, htf_tf_ms)] = htf
    return map_htf_to_tf(tf_close_t, htf["close_t"], htf["c"], span)


def stop_frac_series(tf, atr_tf, stop_spec, gate_min_stop=30.0):
    closes = tf["c"]
    floor_bps = max(gate_min_stop + 0.5, float(stop_spec.get("min_bps", gate_min_stop + 0.5)))
    cap_bps = float(stop_spec.get("max_bps", 2000.0))
    mode = stop_spec["mode"]
    if mode == "fixed":
        b = min(cap_bps, max(floor_bps, float(stop_spec["bps"])))
        return [b / 10000.0] * len(closes)
    if mode == "atr":
        m = float(stop_spec["mult"])
        return [min(cap_bps, max(floor_bps, m * a / c * 10000.0 if c > 0 else floor_bps)) / 10000.0 for a, c in zip(atr_tf, closes)]
    if mode == "sigma":
        sig = rolling_sigma_bps(closes, 20)
        return [min(cap_bps, max(floor_bps, float(stop_spec.get("mult", 2.0)) * s)) / 10000.0 for s in sig]
    raise ValueError(mode)


def compute_signal_tf(coin, tf_ms, kind, params, stop_spec, gate_min_stop=30.0, train_bounds=None):
    """Return (dirs_tf, sfr_tf, atr_tf, flip_tf_target) on tf bars."""
    tf = QC.G["TF"][(coin, tf_ms)]
    n = len(tf["c"])
    gate = gate_min_stop
    if kind in ("ema_cross", "donchian", "rsi_mr", "bollinger_mr", "macd_cross"):
        htf_map = None
        if params.get("trend_span"):
            ts = params["trend_span"]
            htf_map = {ts: htf_pairs(coin, tf["close_t"], ts)}
        dirs, _, atr_tf = build_signal(tf, kind, params, htf_map)
        # Optional UTC hour-block filter: params["utc_hours"] = [h_start, h_end) in UTC
        if params.get("utc_hours"):
            h0, h1 = params["utc_hours"]
            for i in range(n):
                if dirs[i]:
                    hr = (tf["close_t"][i] // 3_600_000) % 24
                    ok = (h0 <= hr < h1) if h0 <= h1 else (hr >= h0 or hr < h1)
                    if not ok:
                        dirs[i] = 0
        sfr_tf = stop_frac_series(tf, atr_tf, stop_spec, gate)
        flip_tf = dirs
        return dirs, sfr_tf, atr_tf, flip_tf

    if kind == "vol_breakout":
        from autotrader.backtest_hl import atr_series
        atr_tf = atr_series(tf["h"], tf["l"], tf["c"], 14)
        nb = params["lookback"]
        vlook = params.get("vol_lookback", 20)
        vmin = params["vol_mult"]
        trend_ts = params.get("trend_span")
        tpairs = htf_pairs(coin, tf["close_t"], trend_ts) if trend_ts else None
        dirs = [0] * n
        vols = tf["v"]
        for i in range(max(nb, vlook, 50) + 3, n):
            vmean = sum(vols[i - vlook:i]) / vlook
            if vmean <= 0 or vols[i] < vmin * vmean:
                continue
            hh = max(tf["h"][i - nb:i])
            ll = min(tf["l"][i - nb:i])
            side = 1 if tf["c"][i] > hh else (-1 if tf["c"][i] < ll else 0)
            if side and tpairs is not None and tpairs[i][0] is not None and tpairs[i][1] is not None:
                e, hc = tpairs[i]
                if side == 1 and hc <= e:
                    continue
                if side == -1 and hc >= e:
                    continue
            if side:
                dirs[i] = side
        sfr_tf = stop_frac_series(tf, atr_tf, stop_spec, gate)
        return dirs, sfr_tf, atr_tf, dirs

    if kind == "xs_mom":
        # Cross-sectional relative strength: long top K / short bottom K (or long-only top K via variant direction)
        from autotrader.backtest_hl import atr_series
        atr_tf = atr_series(tf["h"], tf["l"], tf["c"], 14)
        lb = params["lookback_bars"]  # bars of lookback
        reb = params["rebalance_bars"]
        topk = params.get("top_k", 1)
        long_short = params.get("ls_mode", "ls")  # "ls" or "lo"
        all_coins = QC.COINS
        closes_mat = {c: QC.G["TF"][(c, tf_ms)]["c"] for c in all_coins}
        times_tf = tf["t"]
        targets = {c: 0 for c in all_coins}
        dirs = [0] * n  # coin-specific entries emitted at rebalance bars
        sfr_tf = stop_frac_series(tf, atr_tf, stop_spec, gate)
        flip_tf = [0] * n
        # Precompute rank matrix per bar shared in G cache to avoid recomputing ranks per coin
        rk_cache = QC.G.setdefault("_XS_RANKS", {})
        rk_key = (tf_ms, lb)
        if rk_key not in rk_cache:
            per_bar_rank = []
            for i in range(n):
                if i <= lb:
                    per_bar_rank.append({c: 0.0 for c in all_coins})
                else:
                    per_bar_rank.append({c: closes_mat[c][i] / closes_mat[c][i - lb] - 1.0 for c in all_coins})
            rk_cache[rk_key] = per_bar_rank
        rets_mat = rk_cache[rk_key]
        reb_schedule = QC.G.setdefault("_XS_SCHED", {})
        sch_key = (tf_ms, lb, reb, topk, long_short)
        if sch_key not in reb_schedule:
            sched = []
            for i in range(n):
                if i % reb != 0 or i <= lb:
                    sched.append({})
                    continue
                rm = rets_mat[i]
                ranked = sorted(all_coins, key=lambda c: rm[c], reverse=True)
                d = {}
                for c in ranked[:topk]:
                    d[c] = 1
                if long_short == "ls":
                    for c in ranked[-topk:]:
                        d[c] = -1
                sched.append(d)
            reb_schedule[sch_key] = sched
        sched = reb_schedule[sch_key]
        for i in range(n):
            if i in (0,) or not sched[i]:
                continue
            d = sched[i].get(coin, 0)
            # entry on rebalance bar for any coin with non-zero target
            if d != 0:
                dirs[i] = d
        return dirs, sfr_tf, atr_tf, [0] * n

    if kind == "funding_tilt":
        # Hourly funding z/level extremes on BTC/ETH (complete funding history). side = -sign(funding extreme) contrarian
        from autotrader.backtest_hl import atr_series
        atr_tf = atr_series(tf["h"], tf["l"], tf["c"], 14)
        fmap = QC.G["CD"][coin].get("funding_map") or {}
        lb_h = params.get("fund_lookback_h", 3)
        qlo, qhi = params["q_low_rate"], params["q_high_rate"]
        close_t = tf["close_t"]
        # compute rolling funding mean series only where data present
        fmean = []
        for ct in close_t:
            vals = []
            for h in range(lb_h):
                v = fmap.get(ct - (h + 1) * 3_600_000)
                if v is not None:
                    vals.append(v)
            fmean.append(statistics.mean(vals) if len(vals) >= max(1, lb_h // 2) else None)
        dirs = [0] * n
        last_sig_t = -10**15
        min_gap_ms = params.get("min_gap_min", 360) * 60_000
        for i in range(50, n):
            m = fmean[i]
            if m is None:
                continue
            side = -1 if m >= qhi else (1 if m <= qlo else 0)
            if side and close_t[i] - last_sig_t >= min_gap_ms:
                dirs[i] = side
                last_sig_t = close_t[i]
        sfr_tf = stop_frac_series(tf, atr_tf, stop_spec, gate)
        return dirs, sfr_tf, atr_tf, dirs

    raise ValueError(f"unknown wave2 kind {kind}")


# Precomputed context holder for workers
_CTX_CACHE = {}


def _get_ctx(coin, tf_ms, kind, params, stop_spec, gate_min_stop):
    key = (coin, tf_ms, kind, json.dumps(params, sort_keys=True), json.dumps(stop_spec, sort_keys=True), gate_min_stop)
    if key not in _CTX_CACHE:
        if len(_CTX_CACHE) > 120:
            _CTX_CACHE.clear()
        dirs_tf, sfr_tf, atr_tf, flip_tf = compute_signal_tf(coin, tf_ms, kind, params, stop_spec, gate_min_stop)
        _CTX_CACHE[key] = (dirs_tf, sfr_tf, atr_tf)
    return _CTX_CACHE[key]


def run_wave2_variant(kind, tf_ms, params, stop_spec, variant, s_range, cost_mode="mainnet", exec_mode="T/T", keep_trades=False):
    port = default_port_cfg()
    if variant.get("cooldown_min") is not None:
        port["cooldown_minutes"] = float(variant["cooldown_min"])
    if variant.get("clusters") == "none":
        port["correlation_clusters"] = {}
        port["cluster_max_positions"] = 99
    if variant.get("leverage") is not None:
        port["leverage"] = float(variant["leverage"])
        port["max_leverage"] = max(port["max_leverage"], float(variant["leverage"]))
    port["watch_coins"] = list(QC.UNIVERSES.get(variant.get("watch", "ALL6"), QC.UNIVERSES["ALL6"]))

    em = EXEC_MODES[exec_mode]
    exit_cfg = {
        "tp_rr": float(variant.get("tp_rr", 2.0)),
        "exit_on_signal_flip": bool(variant.get("exit_flip", False)),
        "time_stop_1m_bars": int(variant.get("time_stop", 0) or 0),
        "trailing_atr_mult": float(variant.get("trail", 0.0) or 0.0),
        "direction": variant.get("direction", "both"),
        "maker_tp": bool(em["maker_tp"]),
    }
    need_flip = exit_cfg["exit_on_signal_flip"]
    need_atr = exit_cfg["trailing_atr_mult"] > 0
    import bisect as _bs
    s_start, s_end = s_range
    events_by_k = [None] * s_end
    atr_by, flip_by = {}, {}
    for c in port["watch_coins"]:
        dirs_tf, sfr_tf, atr_tf = _get_ctx(c, tf_ms, kind, params, stop_spec, float(port["min_stop_bps"]))
        maps = QC.G["MAPS"][(c, tf_ms)]
        sb = maps["sig_bars"]
        ks = maps["sig_bar_ks"]
        lo_k = _bs.bisect_left(ks, s_start)
        hi_k = _bs.bisect_left(ks, s_end)
        closes_tf = QC.G["TF"][(c, tf_ms)]["c"]
        for k, j, sct in sb[lo_k:hi_k]:
            d = dirs_tf[j]
            if d:
                ev = (c, d, sfr_tf[j], closes_tf[j], sct)
                if events_by_k[k] is None:
                    events_by_k[k] = [ev]
                else:
                    events_by_k[k].append(ev)
        if need_flip:
            flip_by[c] = QC._MappedSeq([0] + dirs_tf, maps["jc1"])
        if need_atr:
            atr_by[c] = QC._MappedSeq([0.0] + list(atr_tf), maps["idx1"])

    tr, meta = run_portfolio_backtest(
        QC.G["CD"], {}, {}, {}, atr_by, QC.COST_MODES[cost_mode], port, exit_cfg=exit_cfg,
        start_idx=s_range[0], end_idx=s_range[1], entry_mode=em["entry_mode"],
        coin_max_lev=QC.MAINNET_MAX_LEV, maker_offset_bps=em["maker_offset_bps"],
        flip_dirs_by_1m=flip_by if need_flip else None, sigct_by_1m=None, events_override=events_by_k,
    )
    summ = summarize_trades(tr, meta)
    if keep_trades:
        return summ, tr, meta
    return summ


def spec_tag(kind, tf_ms, params, stop_spec):
    tf_lbl = {60_000: "1m", 300_000: "5m", 900_000: "15m", 3_600_000: "1h", 14_400_000: "4h"}[tf_ms]
    base = f"{kind}@{tf_lbl}"
    if kind == "ema_cross":
        base += f"({params['fast']},{params['slow']})"
    elif kind == "donchian":
        base += f"({params['lookback']})"
    elif kind == "vol_breakout":
        base += f"({params['lookback']},v{params['vol_mult']:g})"
    elif kind == "rsi_mr":
        base += f"({params.get('rsi_period',7)},{params.get('rsi_low'):g}/{params.get('rsi_high'):g})"
    elif kind == "xs_mom":
        base += f"(lb{params['lookback_bars']},k{params['top_k']},{params['ls_mode']},reb{params['rebalance_bars']})"
    elif kind == "funding_tilt":
        base += f"(lb{params.get('fund_lookback_h',3)}h,{params.get('quant_tag','')})"
    if params.get("trend_span"):
        base += f"|{params['trend_span']}"
    if params.get("utc_hours"):
        base += f"|h{params['utc_hours'][0]}-{params['utc_hours'][1]}"
    return base


def variant_tag(stop_spec, v):
    st = stop_spec
    ss = f"{st['bps']:g}bp" if st["mode"] == "fixed" else f"{st['mult']:g}atr"
    ex = f"tp{v['tp_rr']:g}" if not v.get("exit_flip") else "flip"
    if v.get("time_stop"):
        ex += f"/ts{v['time_stop']}m"
    if v.get("trail"):
        ex += f"/tr{v['trail']:g}"
    parts = [ss, ex, v.get("direction", "both"), v.get("watch", "ALL6")]
    if v.get("clusters") == "none":
        parts.append("nocl")
    if v.get("cooldown_min") not in (None, 10.0):
        parts.append(f"cd{v['cooldown_min']:g}")
    return "|".join(parts)


def _w2_batch_worker(task):
    kind, tf_ms, params = task["kind"], task["tf_ms"], task["params"]
    s0, s1 = task["s_range"]
    out = []
    for item in task["items"]:
        stop_spec, v = item["stop"], item["v"]
        summ = run_wave2_variant(kind, tf_ms, params, stop_spec, v, (s0, s1), task.get("cost_mode", "mainnet"), task.get("exec_mode", "T/T"), keep_trades=False)
        lbl = f"{spec_tag(kind, tf_ms, params, stop_spec)} :: {variant_tag(stop_spec, v)} [{task.get('exec_mode', 'T/T')}]"
        out.append({
            "vid": item["vid"], "kind": kind, "tf_ms": tf_ms, "params": params, "stop": stop_spec, "variant": v,
            "exec_mode": task.get("exec_mode", "T/T"), "label": lbl, "summary": summ,
        })
    return out


def build_wave2_jobs(S):
    """Build deterministic Wave 2 candidate list (each item carries its own stop & variant)."""
    candidates = []

    def add(kind, tf_ms, params, stop_spec, v, exec_modes=("T/T",)):
        candidates.append({
            "kind": kind, "tf_ms": tf_ms, "params": params, "stop": stop_spec, "variant": v, "exec_modes": list(exec_modes),
        })

    # 1. 4h & 1h low-churn trend + Turtle Donchian (maker TP + maker entry variants included from start)
    for tf_ms, label in ((QC.TF_MS["4h"], "4h"), (QC.TF_MS["1h"], "1h")):
        pairs = [(12, 48), (20, 100), (50, 200)] if label == "4h" else [(5, 20), (12, 48), (20, 100), (50, 200)]
        for fast, slow in pairs:
            for tr in (None, "4h200"):
                if tr and label == "4h":
                    continue  # 4h trend on 4h is redundant
                p = {"fast": fast, "slow": slow}
                if tr:
                    p["trend_span"] = tr
                for st in ([{"mode": "fixed", "bps": 200}, {"mode": "fixed", "bps": 400}, {"mode": "atr", "mult": 2.0}, {"mode": "atr", "mult": 3.0}] if label == "4h"
                           else [{"mode": "fixed", "bps": 100}, {"mode": "fixed", "bps": 200}, {"mode": "atr", "mult": 2.0}]):
                    for v in [
                        {"tp_rr": 2.0}, {"tp_rr": 3.0}, {"tp_rr": 99.0, "exit_flip": True},
                    ]:
                        for direction, watch in (("both", "ALL6"), ("long", "ALL6"), ("short", "ALL6"), ("both", "MAJ3"), ("both", "BTCETH")):
                            vv = dict(v, direction=direction, watch=watch, cooldown_min=10.0)
                            # default T/T + selected M/MT coverage (deterministic crc32 hash)
                            import zlib
                            ems = ["T/T", "M/MT"] if zlib.crc32(json.dumps(vv, sort_keys=True).encode()) % 2 == 0 else ["T/T"]
                            add("ema_cross", tf_ms, p, st, vv, ems)
        # Donchian / Turtle on 4h, 1h
        lbs = (20, 55) if label == "4h" else (24, 48, 96)
        for lb in lbs:
            for tr in (None, "4h200" if label == "1h" else None):
                if label == "4h" and tr:
                    continue
                p = {"lookback": lb}
                if tr:
                    p["trend_span"] = tr
                for st in ([{"mode": "atr", "mult": 2.0}, {"mode": "atr", "mult": 3.0}, {"mode": "fixed", "bps": 300}] if label == "4h"
                           else [{"mode": "atr", "mult": 2.0}, {"mode": "fixed", "bps": 150}]):
                    for v in ({"tp_rr": 2.0}, {"tp_rr": 99.0, "trail": 3.0}, {"tp_rr": 99.0, "exit_flip": True}):
                        for direction, watch in (("both", "ALL6"), ("long", "ALL6"), ("both", "MAJ3")):
                            vv = dict(v, direction=direction, watch=watch, cooldown_min=0.0, clusters="none")
                            add("donchian", tf_ms, p, st, vv, ("T/T", "M/MT"))

    # 2. Volume-confirmed breakout on 15m / 1h
    for tf_ms in (QC.TF_MS["15m"], QC.TF_MS["1h"]):
        for lb in (20, 40):
            for vmult in (1.5, 2.5):
                for tr in (None, "1h200"):
                    p = {"lookback": lb, "vol_mult": vmult}
                    if tr:
                        p["trend_span"] = tr
                    for st in ([{"mode": "fixed", "bps": 80}, {"mode": "fixed", "bps": 150}, {"mode": "atr", "mult": 2.0}]):
                        for ex in ({"tp_rr": 1.5}, {"tp_rr": 2.5}, {"tp_rr": 3.0, "time_stop": 360}):
                            for direction in ("both", "long"):
                                vv = dict(ex, direction=direction, watch="ALL6", cooldown_min=10.0)
                                add("vol_breakout", tf_ms, p, st, vv, ("T/T", "M/MT"))

    # 3. Cross-sectional momentum rotation on 1h and 4h (every rebalance bar positions refresh via time_stop)
    for tf_ms, label in ((QC.TF_MS["1h"], "1h"), (QC.TF_MS["4h"], "4h")):
        for lb, reb, reb_min in (
            (12, 4, 240), (24, 6, 360), (24, 12, 720), (72, 24, 1440),
        ) if label == "1h" else (
            (6, 2, 480), (6, 4, 960), (18, 6, 1440),
        ):
            for topk, ls_mode in ((1, "ls"), (1, "lo"), (2, "lo")):
                p = {"lookback_bars": lb, "rebalance_bars": reb, "top_k": topk, "ls_mode": ls_mode}
                for st in ([{"mode": "atr", "mult": 2.5}, {"mode": "fixed", "bps": 250}]):
                    for direction in (("both", "long") if ls_mode == "ls" else ("both",)):
                        vv = {
                            "tp_rr": 99.0, "time_stop": reb_min - 2, "direction": direction,
                            "watch": "ALL6", "cooldown_min": 0.0, "clusters": "none",
                        }
                        add("xs_mom", tf_ms, p, st, vv, ("T/T", "M/MT"))

    # 4. Funding-rate extreme contrarian tilt on BTC & ETH (complete hourly funding history)
    # Compute TRAIN-only quantiles of hourly funding for BTC & ETH first
    fvals = {}
    train_s0, train_s1 = S["train"]
    t_tr0, t_tr1 = QC.G["TL"][train_s0], QC.G["TL"][train_s1]
    for c in ("BTC", "ETH"):
        fm = QC.G["CD"][c].get("funding_map", {})
        vals = sorted(v for h, v in fm.items() if t_tr0 <= h < t_tr1)
        if len(vals) > 200:
            fvals[c] = (vals[int(len(vals) * 0.85)], vals[int(len(vals) * 0.15)], vals)
    # Use common quantiles (BTC & ETH combined TRAIN distribution) so both coins share thresholds
    if fvals:
        all_v = sorted(v for _, _, vv in fvals.values() for v in vv)
        qhi = all_v[int(len(all_v) * 0.85)]
        qlo = all_v[int(len(all_v) * 0.15)]
        qhi2, qlo2 = all_v[int(len(all_v) * 0.95)], all_v[int(len(all_v) * 0.05)]
        for q_lo, q_hi, tag in ((qlo, qhi, "q15/85"), (qlo2, qhi2, "q5/95")):
            for tf_ms in (QC.TF_MS["1h"], QC.TF_MS["4h"]):
                for lbh in (1, 8):
                    p = {"fund_lookback_h": lbh, "q_low_rate": q_lo, "q_high_rate": q_hi, "min_gap_min": 240, "quant_tag": tag}
                    for st in ({"mode": "fixed", "bps": 150}, {"mode": "atr", "mult": 2.0}):
                        for v in ({"tp_rr": 1.5}, {"tp_rr": 2.0}, {"tp_rr": 2.0, "time_stop": 720}):
                            for direction in ("both", "long"):
                                cd_min = 0.0 if v.get("time_stop") else 30.0
                                vv = dict(v, direction=direction, watch="BTCETH", cooldown_min=cd_min)
                                add("funding_tilt", tf_ms, p, st, vv, ("T/T", "M/MT"))

    # 5. Session-filtered momentum & mean-reversion (UTC blocks from TRAIN hour curve candidates)
    for h0, h1 in ((12, 18), (6, 12), (0, 6), (18, 24)):
        for tf_ms, kind, p in (
            (QC.TF_MS["15m"], "ema_cross", {"fast": 12, "slow": 48}),
            (QC.TF_MS["15m"], "donchian", {"lookback": 20}),
            (QC.TF_MS["5m"], "rsi_mr", {"rsi_period": 7, "rsi_low": 25, "rsi_high": 75}),
        ):
            pp = dict(p, utc_hours=[h0, h1])
            for st in ({"mode": "fixed", "bps": 80}, {"mode": "atr", "mult": 2.0}):
                for v in ({"tp_rr": 1.5}, {"tp_rr": 2.0}, {"tp_rr": 2.5}):
                    vv = dict(v, direction="both", watch="ALL6", cooldown_min=10.0)
                    add(kind, tf_ms, pp, st, vv, ("T/T", "M/MT"))
    return candidates


def group_tasks(cands, s_range, exec_mode_filter=None, max_variants_per_task=25):
    grouped = {}
    for vid, c in enumerate(cands):
        for em in c["exec_modes"]:
            if exec_mode_filter and em not in exec_mode_filter:
                continue
            key = (c["kind"], c["tf_ms"], json.dumps(c["params"], sort_keys=True), json.dumps(c["stop"], sort_keys=True), em)
            grouped.setdefault(key, []).append((vid, {"vid": vid, "stop": c["stop"], "v": c["variant"]}))
    tasks = []
    for (kind, tf_ms, pjs, sjs, em), items in grouped.items():
        params = json.loads(pjs)
        for i in range(0, len(items), max_variants_per_task):
            tasks.append({
                "kind": kind, "tf_ms": tf_ms, "params": params,
                "items": [it[1] for it in items[i:i + max_variants_per_task]],
                "s_range": s_range, "cost_mode": "mainnet", "exec_mode": em,
            })
    return tasks


def run_wave2(pool):
    print("\n=== WAVE 2: Expanded edge hunt on TRAIN (Sep 1 - Oct 25), then VAL (Oct 25 - Nov 25) ===", flush=True)
    t0 = time.time()
    if "TF" not in QC.G:
        QC.init_shared()
    S = QC.G["SLICES"]
    cands = build_wave2_jobs(S)
    tasks_tr = group_tasks(cands, S["train"], max_variants_per_task=20)
    total_runs = sum(len(t["items"]) for t in tasks_tr)
    print(f"Wave 2 TRAIN configs (incl execution modes): {total_runs} across {len(tasks_tr)} tasks", flush=True)

    tr_rows = []
    done = 0
    for res_list in pool.imap_unordered(_w2_batch_worker, tasks_tr, chunksize=1):
        for r in res_list:
            s = r["summary"]
            tr_rows.append({
                "vid": r["vid"], "kind": r["kind"], "tf_ms": r["tf_ms"], "params": r["params"], "stop": r["stop"], "variant": r["variant"],
                "exec_mode": r["exec_mode"], "label": r["label"],
                "n": s["n"], "pnl": s["pnl"], "fees": s["fees"], "pf": s["pf"], "wr": s["win_rate"], "t": s["t_stat"],
                "exp": s["exp_per_trade"], "dd": s["max_dd"], "sr_ann": s["daily_sharpe"], "halted": s["halted_dd"],
                "funnel_no_fill": (s.get("funnel") or {}).get("maker_no_fill", 0),
            })
        done += 1
        if done % 100 == 0 or done == len(tasks_tr):
            print(f"  Wave2 TRAIN {done}/{len(tasks_tr)} tasks ({len(tr_rows)} runs) in {time.time()-t0:.0f}s", flush=True)
    with gzip.open(QC.REPORT_DIR / "wave2_train.json.gz", "wt") as f:
        for r in tr_rows:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")

    # Cross-execution comparison of identical signal logic on TRAIN (before selection): how much does M/MT save?
    same_tv = {}
    for r in tr_rows:
        key = (json.dumps(r["params"], sort_keys=True), r["tf_ms"], r["kind"], json.dumps(r["stop"], sort_keys=True), json.dumps(r["variant"], sort_keys=True))
        same_tv.setdefault(key, {})[r["exec_mode"]] = r
    paired = [(v["T/T"], v["M/MT"]) for v in same_tv.values() if "T/T" in v and "M/MT" in v and v["T/T"]["n"] >= 20 and v["M/MT"]["n"] >= 10]
    if paired:
        dpnl = [b["pnl"] - a["pnl"] for a, b in paired]
        dfees = [a["fees"] - b["fees"] for a, b in paired]
        print(f"Maker-entry+maker-TP vs T/T on same TRAIN signal ({len(paired)} pairs): median dPnL ${statistics.median(dpnl):.3f}, mean dPnL ${statistics.mean(dpnl):.3f}, mean fee saved ${statistics.mean(dfees):.3f}", flush=True)

    # Pre-registered Wave 2 VAL selection from TRAIN ONLY:
    # Pool: top 400 by t among n>=30 & pnl>0 & !halted + top 5 per kind family (n>=25 & pnl>0) + top 100 by M/MT exec mode
    vmap = {}
    for r in sorted(tr_rows, key=lambda r: r["t"], reverse=True):
        if r["n"] >= 30 and r["pnl"] > 0 and not r["halted"]:
            vmap.setdefault(r["vid"], {})[(r["exec_mode"])] = r
    # Pick per (vid) the best exec_mode on TRAIN (so exec mode itself is preselected on TRAIN, then validated on VAL!)
    best_per_vid = []
    for vid, modes in vmap.items():
        bm = max(modes.values(), key=lambda r: (r["pnl"] > 0, r["t"]))
        best_per_vid.append(bm)
    sel = []
    sel.extend(sorted(best_per_vid, key=lambda r: r["t"], reverse=True)[:400])
    # family diversity top 4 per kind
    fc = Counter()
    for r in sorted(best_per_vid, key=lambda r: r["t"], reverse=True):
        if fc[r["kind"]] < 4:
            sel.append(r)
            fc[r["kind"]] += 1
    # ensure maker exec modes represented: top 60 M/MT / M0 by t
    sel.extend(sorted([r for r in best_per_vid if r["exec_mode"] != "T/T"], key=lambda r: r["t"], reverse=True)[:60])
    uniq = { (r["vid"], r["exec_mode"]): r for r in sel }
    sel_list = list(uniq.values())
    print(f"Wave 2 VAL candidate pool: {len(sel_list)}", flush=True)

    val_cands = []
    for r in sel_list:
        val_cands.append({
            "kind": r["kind"], "tf_ms": r["tf_ms"], "params": r["params"], "stop": r["stop"],
            "variant": r["variant"], "exec_modes": [r["exec_mode"]],
        })
    # Keep original vid mapping: build custom tasks directly to preserve vid & exec_mode pairing
    vtasks = []
    by_sig_exec = {}
    for r in sel_list:
        key = (r["kind"], r["tf_ms"], json.dumps(r["params"], sort_keys=True), json.dumps(r["stop"], sort_keys=True), r["exec_mode"])
        by_sig_exec.setdefault(key, []).append({"vid": r["vid"], "stop": r["stop"], "v": r["variant"]})
    for (kind, tf_ms, pjs, sjs, em), items in by_sig_exec.items():
        for i in range(0, len(items), 25):
            vtasks.append({"kind": kind, "tf_ms": tf_ms, "params": json.loads(pjs), "items": items[i:i + 25], "s_range": S["val"], "cost_mode": "mainnet", "exec_mode": em})
    vtasks_tv = [dict(t, s_range=S["train_val"]) for t in vtasks]
    return _wave2_val_finish(pool, sel_list, vtasks, vtasks_tv, tr_rows, t0)


def _wave2_val_finish(pool, sel_list, vtasks, vtasks_tv, tr_rows, t0):
    # Encode tag in item vid string for clean split
    enc_v = []
    for tag, tlist in (("val", vtasks), ("tv", vtasks_tv)):
        for t in tlist:
            enc = dict(t)
            enc["items"] = [dict(it, vid=f"{tag}::{it['vid']}") for it in t["items"]]
            enc_v.append(enc)
    val_s, tv_s = {}, {}
    for out_list in pool.imap_unordered(_w2_raw_summary_worker, enc_v, chunksize=1):
        for vid_tag, summ in out_list:
            tag, vid_s = vid_tag.split("::", 1)
            if tag == "val":
                val_s[int(vid_s)] = summ
            else:
                tv_s[int(vid_s)] = summ

    train_lookup = {}
    for r in tr_rows:
        # map back the exact run by (vid, exec_mode)
        train_lookup[(r["vid"], r["exec_mode"])] = r

    merged = []
    for r in sel_list:
        va = val_s.get(r["vid"])
        tv = tv_s.get(r["vid"])
        tr = train_lookup.get((r["vid"], r["exec_mode"]))
        if va and tv and tr:
            merged.append({
                "vid": r["vid"], "kind": r["kind"], "tf_ms": r["tf_ms"], "params": r["params"], "stop": r["stop"], "variant": r["variant"],
                "exec_mode": r["exec_mode"], "label": r["label"], "train": tr, "val": va, "train_val": tv,
            })
    save_json_w2("wave2_merged_val.json", merged)

    elig = [m for m in merged if m["train"]["n"] >= 30 and m["val"]["n"] >= 20 and m["train"]["pnl"] > 0 and m["val"]["pnl"] > 0
            and not m["train_val"]["halted_dd"] and m["train_val"]["max_dd"] <= 24.0]
    # Use t-stat computed directly on train & val summaries (val summary has t_stat from engine)
    elig.sort(key=lambda m: (min(m["train"]["t"], m["val"]["t_stat"]), m["train_val"]["t_stat"]), reverse=True)
    finals = []
    fc = Counter()
    for m in elig:
        if fc[m["kind"]] < 4:
            finals.append(m)
            fc[m["kind"]] += 1
        if len(finals) >= 20:
            break
    save_json_w2("wave2_shortlist.json", {
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "n_eligible": len(elig), "finalists": finals,
    })
    print(f"Wave 2 eligible Track A2: {len(elig)} -> {len(finals)} finalists frozen BEFORE OOS.", flush=True)
    for m in finals[:15]:
        print(f"  W2 {m['label'][:105]} | tr ${m['train']['pnl']:.2f} (t={m['train']['t']:.2f},n={m['train']['n']}) | val ${m['val']['pnl']:.2f} (t={m['val']['t_stat']:.2f},n={m['val']['n']})", flush=True)
    print(f"Wave 2 TRAIN+VAL done in {time.time()-t0:.1f}s", flush=True)
    return finals


def _w2_raw_summary_worker(task):
    out = []
    for item in task["items"]:
        s = run_wave2_variant(task["kind"], task["tf_ms"], task["params"], item["stop"], item["v"],
                              (task["s_range"][0], task["s_range"][1]), task.get("cost_mode", "mainnet"), task.get("exec_mode", "T/T"), keep_trades=False)
        out.append((item["vid"], s))
    return out


def save_json_w2(name, obj):
    p = QC.REPORT_DIR / name
    with p.open("w") as f:
        json.dump(obj, f, indent=2)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--procs", type=int, default=10)
    args = ap.parse_args()
    QC.init_shared()
    ctx = mp.get_context("fork")
    with ctx.Pool(processes=args.procs) as pool:
        run_wave2(pool)
