"""Shared data, signal-mapping and worker harness for HL quant research campaign."""
import bisect
import json
import math
import pickle
import statistics
from datetime import datetime, timezone
from pathlib import Path

from autotrader.backtest_hl import (
    MAINNET_COSTS_BPS,
    STRESS_MAINNET_COSTS_BPS,
    TESTNET_COSTS_BPS,
    build_signal,
    default_port_cfg,
    map_htf_to_tf,
    resample_1m_to_tf,
    rolling_sigma_bps,
    run_portfolio_backtest,
    summarize_trades,
)

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "backtest_cache"
REPORT_DIR = ROOT / "data" / "reports" / "hl_quant_2026-12-25"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

COINS = ["BTC", "ETH", "SOL", "NEAR", "HYPE", "XMR"]
TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}
HTF_TRENDS = {"1h50": (3_600_000, 50), "1h200": (3_600_000, 200), "4h200": (14_400_000, 200)}
UNIVERSES = {
    "ALL6": ["BTC", "ETH", "SOL", "NEAR", "HYPE", "XMR"],
    "MAJ3": ["BTC", "ETH", "SOL"],
    "BTCETH": ["BTC", "ETH"],
    "NOHYPE": ["BTC", "ETH", "SOL", "NEAR", "XMR"],
}
MAINNET_MAX_LEV = {"BTC": 40, "ETH": 25, "SOL": 20, "NEAR": 10, "HYPE": 10, "XMR": 5}

ZERO_COSTS = {"slip_bps": {c: 0.0 for c in COINS}, "taker_fee_bps": 0.0, "maker_fee_bps": 0.0, "stop_slip_bps": 0.0, "tp_slip_bps": 0.0}
FEES_ONLY_COSTS = {"slip_bps": {c: 0.0 for c in COINS}, "taker_fee_bps": 4.5, "maker_fee_bps": 1.5, "stop_slip_bps": 0.0, "tp_slip_bps": 0.0}

COST_MODES = {
    "zero": ZERO_COSTS,
    "fees_only": FEES_ONLY_COSTS,
    "mainnet": MAINNET_COSTS_BPS,
    "stress": STRESS_MAINNET_COSTS_BPS,
    "testnet": TESTNET_COSTS_BPS,
}

LIVE_BASELINE_SPEC = {
    "kind": "ema_cross",
    "tf_ms": 60_000,
    "params": {"fast": 12, "slow": 48},
    "stop": {"mode": "sigma", "mult": 2.0, "min_bps": 30.5, "max_bps": 150.0},
    "variant": {"tp_rr": 2.0, "direction": "both", "watch": "ALL6", "cooldown_min": 10.0},
}

G = {}


def utc_ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def load_native(env_label, iv):
    out = {}
    for c in COINS:
        with (CACHE / f"hl_{env_label}_{iv}_{c}.pkl").open("rb") as f:
            out[c] = pickle.load(f)
    return out


def prepare_tfs_for_cd(cd, coin, tf_keys=("1m", "5m", "15m", "1h")):
    res = {}
    for tk in tf_keys:
        tf = resample_1m_to_tf(cd[coin]["t"], cd[coin]["o"], cd[coin]["h"], cd[coin]["l"], cd[coin]["c"], cd[coin]["v"], TF_MS[tk])
        res[(coin, TF_MS[tk])] = tf
    return res


def init_shared(cd=None, native_mode=False):
    if cd is None:
        raw = {}
        for c in COINS:
            with (CACHE / f"binance_perp_1m_{c}.pkl").open("rb") as f:
                raw[c] = pickle.load(f)
        common_t = sorted(set.intersection(*(set(raw[c]["t"]) for c in COINS)))
        tset = set(common_t)
        cd = {}
        for c in COINS:
            r = raw[c]
            if len(r["t"]) == len(common_t) and r["t"][0] == common_t[0] and r["t"][-1] == common_t[-1]:
                d = {"t": r["t"], "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": r["v"]}
            else:
                idx_map = {t: i for i, t in enumerate(r["t"])}
                ix = [idx_map[t] for t in common_t]
                d = {k: [r[k][i] for i in ix] for k in ("t", "o", "h", "l", "c", "v")}
            cd[c] = d
        with (CACHE / "hl_main_funding_all.pkl").open("rb") as f:
            fmaps_raw = pickle.load(f)
        t0, t1 = common_t[0], common_t[-1]
        for c in COINS:
            fmap = {}
            src_raw = fmaps_raw.get(c, {})
            src = {}
            for k, v in src_raw.items():
                src[(k // 3_600_000) * 3_600_000] = v
            vals = list(src.values())
            med = statistics.median(vals) if vals else 0.0000125
            h0 = (t0 // 3_600_000 + 1) * 3_600_000
            for h in range(h0, t1 + 1, 3_600_000):
                fmap[h] = src.get(h, med)
            cd[c]["funding_map"] = fmap

    t_arr = cd["BTC"]["t"]
    G["CD"] = cd
    G["TL"] = t_arr
    tfs = {}
    maps = {}
    for c in COINS:
        tfs.update(prepare_tfs_for_cd(cd, c, ("1m", "5m", "15m", "1h")))
        for tf_ms in TF_MS.values():
            if (c, tf_ms) not in tfs:
                tfs[(c, tf_ms)] = resample_1m_to_tf(cd[c]["t"], cd[c]["o"], cd[c]["h"], cd[c]["l"], cd[c]["c"], cd[c]["v"], tf_ms)
    # Native cross-check: build 15m tf map on 15m execution timeline (t = bar open times)
    if native_mode:
        tfs = {}
        maps = {}
        for c in COINS:
            exec_bars = {
                "t": cd[c]["t"][1:],
                "o": cd[c]["o"][1:], "h": cd[c]["h"][1:], "l": cd[c]["l"][1:],
                "c": cd[c]["c"][1:], "v": cd[c]["v"][1:],
                "funding_map": cd[c].get("funding_map"),
            }
            cd[c] = exec_bars
            tfs[(c, TF_MS["15m"])] = resample_1m_to_tf(cd[c]["t"], cd[c]["o"], cd[c]["h"], cd[c]["l"], cd[c]["c"], cd[c]["v"], TF_MS["15m"])
            tfs[(c, TF_MS["1h"])] = resample_1m_to_tf(cd[c]["t"], cd[c]["o"], cd[c]["h"], cd[c]["l"], cd[c]["c"], cd[c]["v"], TF_MS["1h"])
        G["CD"] = cd
        G["TL"] = cd["BTC"]["t"]
        t_arr = G["TL"]

    G["TF"] = tfs
    for (c, tf_ms), tf in tfs.items():
        ct = tf["close_t"]
        n1 = len(t_arr)
        active_j1 = [0] * n1
        sigct = [0] * n1
        j = 0
        # compute directly via bisect on close_times for exact match with map_tf_signals_to_1m
        for k, t in enumerate(t_arr):
            j = bisect.bisect_right(ct, t) - 1
            if j >= 0 and t - ct[j] < 60000:
                active_j1[k] = j + 1
                sigct[k] = ct[j]
        jc1 = [x + 1 for x in tf["idx_at_close_1m"]]
        idx1 = [x + 1 for x in tf["idx_for_1m"]]
        sig_bars = []
        for k, t in enumerate(t_arr):
            j = bisect.bisect_right(ct, t) - 1
            if j >= 0 and t - ct[j] < 60000:
                sig_bars.append((k, j, ct[j]))
        maps[(c, tf_ms)] = {
            "active_j1": active_j1, "sigct": sigct, "jc1": jc1, "idx1": idx1,
            "sig_bars": sig_bars, "sig_bar_ks": [x[0] for x in sig_bars],
        }
    G["MAPS"] = maps

    tl = G["TL"]
    G["SLICES"] = {
        "train": (bisect.bisect_left(tl, utc_ms(2026, 9, 1)), bisect.bisect_left(tl, utc_ms(2026, 10, 25))),
        "val": (bisect.bisect_left(tl, utc_ms(2026, 10, 25)), bisect.bisect_left(tl, utc_ms(2026, 11, 25))),
        "train_val": (bisect.bisect_left(tl, utc_ms(2026, 9, 1)), bisect.bisect_left(tl, utc_ms(2026, 11, 25))),
        "oos": (bisect.bisect_left(tl, utc_ms(2026, 11, 25)), len(tl)),
        "full_test": (bisect.bisect_left(tl, utc_ms(2026, 9, 1)), len(tl)),
        "last52d": (0, len(tl)),
    }
    return G


_NONSTOP_KEYS = ("fixed_stop_bps", "stop_atr_mult", "stop_mode", "min_stop_bps", "max_stop_bps")


def _signal_cache_key(coin, tf_ms, kind, params):
    p = {k: v for k, v in params.items() if k not in _NONSTOP_KEYS}
    return (coin, tf_ms, kind, json.dumps(p, sort_keys=True))


def get_signal(coin, tf_ms, kind, params):
    wcache = G.setdefault("_WCACHE", {})
    key = _signal_cache_key(coin, tf_ms, kind, params)
    if key in wcache:
        return wcache[key]
    if len(wcache) >= 12:
        wcache.clear()
    tf = G["TF"][(coin, tf_ms)]
    htf_map = None
    ts = params.get("trend_span")
    if ts:
        htf_tf_ms, span = HTF_TRENDS[ts]
        htf = G["TF"].get((coin, htf_tf_ms))
        if htf is None:
            htf = resample_1m_to_tf(G["CD"][coin]["t"], G["CD"][coin]["o"], G["CD"][coin]["h"], G["CD"][coin]["l"], G["CD"][coin]["c"], G["CD"][coin]["v"], htf_tf_ms)
            G["TF"][(coin, htf_tf_ms)] = htf
        htf_map = {ts: map_htf_to_tf(tf["close_t"], htf["close_t"], htf["c"], span)}
    acache = G.setdefault("_ATR_CACHE", {})
    akey = (coin, tf_ms, int(params.get("atr_period", 14)))
    if akey not in acache:
        from autotrader.backtest_hl import atr_series
        acache[akey] = atr_series(tf["h"], tf["l"], tf["c"], akey[2])
    atr_tf = acache[akey]
    if kind == "random_placebo":
        import random as _r
        import zlib
        rng = _r.Random(params["seed"] * 10007 + zlib.crc32(coin.encode()))
        p = float(params.get("prob_per_bar", 0.004))
        dirs_tf = [0] * len(tf["c"])
        for i in range(100, len(dirs_tf)):
            if rng.random() < p:
                dirs_tf[i] = 1 if rng.random() < 0.5 else -1
    else:
        dirs_tf = build_signal(tf, kind, params, htf_map)[0]
    nonzero_j = [i for i, d in enumerate(dirs_tf) if d]
    close_t = tf["close_t"]
    nz_ct = [close_t[i] for i in nonzero_j]
    out = (dirs_tf, atr_tf, nonzero_j, nz_ct)
    wcache[key] = out
    return out


def build_sfr_tf(coin, tf_ms, atr_tf, stop_spec, gate_min_stop=30.0):
    tf = G["TF"][(coin, tf_ms)]
    closes = tf["c"]
    floor_bps = max(gate_min_stop + 0.5, float(stop_spec.get("min_bps", gate_min_stop + 0.5)))
    cap_bps = float(stop_spec.get("max_bps", 1500.0))
    mode = stop_spec["mode"]
    if mode == "fixed":
        bps = min(cap_bps, max(floor_bps, float(stop_spec["bps"])))
        return [bps / 10000.0] * len(closes)
    if mode == "atr":
        mult = float(stop_spec["mult"])
        out = []
        for a, c in zip(atr_tf, closes):
            s = mult * a / c * 10000.0 if c > 0 else floor_bps
            out.append(min(cap_bps, max(floor_bps, s)) / 10000.0)
        return out
    if mode == "sigma":
        scache = G.setdefault("_SIGMA_CACHE", {})
        skey = (coin, tf_ms)
        if skey not in scache:
            scache[skey] = rolling_sigma_bps(closes, 20)
        sig = scache[skey]
        mult = float(stop_spec.get("mult", 2.0))
        return [min(cap_bps, max(floor_bps, mult * s)) / 10000.0 for s in sig]
    raise ValueError(f"unknown stop mode {mode}")


def spec_label(kind, tf_min, params):
    tf_name = {1: "1m", 5: "5m", 15: "15m", 60: "1h", 240: "4h"}[tf_min]
    base = f"{kind}@{tf_name}"
    if kind == "ema_cross":
        base += f"({params['fast']},{params['slow']})"
    elif kind == "macd_cross":
        base += f"({params.get('fast',12)},{params.get('slow',26)},{params.get('sig_span',9)})"
    elif kind == "donchian":
        base += f"({params['lookback']})"
    elif kind == "rsi_mr":
        base += f"({params.get('rsi_period',7)},{params.get('rsi_low',20):g}/{params.get('rsi_high',80):g})"
    elif kind == "random_placebo":
        base += f"({params['seed']})"
    elif kind == "bollinger_mr":
        base += f"({params.get('z_period',20)},{params.get('z_entry',2.0):g})"
    if params.get("trend_span"):
        base += f"|tr:{params['trend_span']}"
    if params.get("min_adx") is not None:
        base += f"|adx>={params['min_adx']:g}"
    return base


def variant_label(v):
    ex = []
    if v.get("exit_flip"):
        ex.append("flip")
    if v.get("time_stop"):
        ex.append(f"ts{v['time_stop']}m")
    if v.get("trail"):
        ex.append(f"trl{v['trail']:g}")
    ex.append(f"tp{v['tp_rr']:g}")
    stop = v["stop"]
    if stop["mode"] == "fixed":
        ss = f"st{stop['bps']:g}"
    elif stop["mode"] == "atr":
        ss = f"st{stop['mult']:g}atr"
    else:
        ss = f"sg{stop.get('mult', 2.0):g}x"
    parts = [ss, "/".join(ex), v.get("direction", "both"), v.get("watch", "ALL6")]
    if v.get("cooldown_min") not in (None, 10.0):
        parts.append(f"cd{v['cooldown_min']:g}")
    if v.get("clusters") == "none":
        parts.append("noclust")
    if v.get("leverage") not in (None, 5.0):
        parts.append(f"lev{v['leverage']:g}")
    if v.get("max_open") not in (None, 2):
        parts.append(f"mo{v['max_open']}")
    return "|".join(parts)


class _MappedSeq:
    __slots__ = ("arr", "idx")

    def __init__(self, arr, idx):
        self.arr = arr
        self.idx = idx

    def __getitem__(self, k):
        return self.arr[self.idx[k]]

    def __len__(self):
        return len(self.idx)


def run_single_config(spec, variant, s_start, s_end, cost_mode="mainnet", entry_mode="taker",
                      maker_offset_bps=1.0, keep_trades=False, port_overrides=None, cost_overrides=None,
                      max_entries_per_bar=2):
    kind, tf_ms, params = spec["kind"], spec["tf_ms"], spec["params"]
    port = default_port_cfg()
    gate_min_stop = float(port.get("min_stop_bps", 30.0))
    if port_overrides:
        port.update(port_overrides)
    gate_min_stop = float(port["min_stop_bps"])
    if variant.get("cooldown_min") is not None:
        port["cooldown_minutes"] = float(variant["cooldown_min"])
    if variant.get("leverage") is not None:
        port["leverage"] = float(variant["leverage"])
        port["max_leverage"] = max(port["max_leverage"], float(variant["leverage"]))
    if variant.get("max_open") is not None:
        port["max_open_positions"] = int(variant["max_open"])
    if variant.get("clusters") == "none":
        port["correlation_clusters"] = {}
        port["cluster_max_positions"] = 99
    if variant.get("risk_per_trade_usd") is not None:
        port["risk_per_trade_usd"] = float(variant["risk_per_trade_usd"])
    port["watch_coins"] = list(UNIVERSES.get(variant.get("watch", "ALL6"), UNIVERSES["ALL6"]))
    if port_overrides and "watch_coins" in port_overrides:
        port["watch_coins"] = list(port_overrides["watch_coins"])

    exit_cfg = {
        "tp_rr": float(variant.get("tp_rr", 2.0)),
        "exit_on_signal_flip": bool(variant.get("exit_flip", False)),
        "time_stop_1m_bars": int(variant.get("time_stop", 0) or 0),
        "trailing_atr_mult": float(variant.get("trail", 0.0) or 0.0),
        "direction": variant.get("direction", "both"),
    }
    cost = dict(COST_MODES[cost_mode] if isinstance(cost_mode, str) else cost_mode)
    if cost_overrides:
        cost = {**cost, **cost_overrides}
    exit_cfg["maker_tp"] = bool(port_overrides.get("maker_tp", False)) if port_overrides else False
    if variant.get("maker_tp") is not None:
        exit_cfg["maker_tp"] = bool(variant["maker_tp"])

    need_flip = exit_cfg["exit_on_signal_flip"]
    need_atr = exit_cfg["trailing_atr_mult"] > 0
    t_1m = G["CD"]["BTC"]["t"]
    t0_ms = t_1m[0]
    events_by_k = [None] * s_end
    atr_by, flip_by = {}, {}
    for c in port["watch_coins"]:
        dirs_tf, atr_tf, nz_j, nz_ct = get_signal(c, tf_ms, kind, params)
        st = spec["stop"]
        floor_bps = max(gate_min_stop + 0.5, float(st.get("min_bps", gate_min_stop + 0.5)))
        cap_bps = float(st.get("max_bps", 1500.0))
        mode_s = st["mode"]
        if mode_s == "sigma":
            scache = G.setdefault("_SIGMA_CACHE", {})
            if (c, tf_ms) not in scache:
                scache[(c, tf_ms)] = rolling_sigma_bps(G["TF"][(c, tf_ms)]["c"], 20)
            sig_bps = scache[(c, tf_ms)]
            mult_s = float(st.get("mult", 2.0))
            stop_arr = sig_bps
        elif mode_s == "atr":
            mult_s = float(st["mult"])
            stop_arr = atr_tf
        else:
            mult_s = min(cap_bps, max(floor_bps, float(st["bps"]))) / 10000.0
            stop_arr = None
        t_start_ms = t_1m[s_start]
        t_end_ms = t_1m[s_end - 1] if s_end > 0 else t_start_ms
        lo = bisect.bisect_left(nz_ct, t_start_ms)
        hi = bisect.bisect_right(nz_ct, t_end_ms)
        closes_tf = G["TF"][(c, tf_ms)]["c"]
        for idx in range(lo, hi):
            j = nz_j[idx]
            sct = nz_ct[idx]
            k = (sct - t0_ms) // 60000
            if k < s_start or k >= s_end or sct > t_1m[k]:
                k = bisect.bisect_left(t_1m, sct)
            if k >= s_end or k < s_start:
                continue
            d = dirs_tf[j]
            if mode_s == "fixed":
                sf = mult_s
            elif mode_s == "sigma":
                sf = min(cap_bps, max(floor_bps, mult_s * stop_arr[j])) / 10000.0
            else:
                cc = closes_tf[j]
                bps = mult_s * stop_arr[j] / cc * 10000.0 if cc > 0 else floor_bps
                sf = min(cap_bps, max(floor_bps, bps)) / 10000.0
            ev = (c, d, sf, closes_tf[j], sct)
            if events_by_k[k] is None:
                events_by_k[k] = [ev]
            else:
                events_by_k[k].append(ev)
        if need_flip:
            maps = G["MAPS"][(c, tf_ms)]
            flip_by[c] = _MappedSeq([0] + dirs_tf, maps["jc1"])
        if need_atr:
            maps = G["MAPS"][(c, tf_ms)]
            atr_by[c] = _MappedSeq([0.0] + list(atr_tf), maps["idx1"])

    tr, meta = run_portfolio_backtest(
        G["CD"], {}, {}, {}, atr_by, cost, port, exit_cfg=exit_cfg,
        start_idx=s_start, end_idx=s_end, entry_mode=entry_mode, coin_max_lev=MAINNET_MAX_LEV,
        maker_offset_bps=maker_offset_bps, flip_dirs_by_1m=flip_by if need_flip else None,
        sigct_by_1m=None, max_entries_per_bar=max_entries_per_bar, events_override=events_by_k,
    )
    summ = summarize_trades(tr, meta, port_cap=float(port["virtual_capital_usd"]))
    if keep_trades:
        return summ, tr, meta
    return summ


def bisect_left_safe(a, x):
    return bisect.bisect_left(a, x)


def worker_eval_batch(task):
    import gc
    gc.disable()
    """task: dict with keys spec, variants (list of (vid, variant)), slice, cost_mode, entry_mode, maker_offset_bps, port_overrides."""
    s_start, s_end = task["s_range"]
    out = []
    keep_trades = task.get("keep_trades", False)
    for vid, v in task["variants"]:
        if task.get("entry_mode", "taker") == "maker" and task.get("maker_offset_bps") is not None:
            mo = task["maker_offset_bps"]
        else:
            mo = v.get("maker_offset_bps", task.get("maker_offset_bps", 1.0))
        summ, tr, meta = None, None, None
        res = run_single_config(
            task["spec"], v, s_start, s_end,
            cost_mode=task.get("cost_mode", "mainnet"),
            entry_mode=task.get("entry_mode", "taker"),
            maker_offset_bps=mo, keep_trades=True,
            port_overrides=task.get("port_overrides"),
            cost_overrides=task.get("cost_overrides"),
            max_entries_per_bar=task.get("max_entries_per_bar", 2),
        )
        summ, tr, meta = res
        row = {"vid": vid, "spec": task["spec"], "variant": v, "summary": summ}
        row["label"] = spec_label(task["spec"]["kind"], task["spec"]["tf_ms"] // 60_000, task["spec"]["params"]) + " :: " + variant_label(v)
        if keep_trades:
            row["trades"] = tr
        out.append(row)
    return out


def make_baseline_spec_variant():
    return (
        {"kind": LIVE_BASELINE_SPEC["kind"], "tf_ms": LIVE_BASELINE_SPEC["tf_ms"],
         "params": dict(LIVE_BASELINE_SPEC["params"]), "stop": dict(LIVE_BASELINE_SPEC["stop"])},
        dict(LIVE_BASELINE_SPEC["variant"]),
    )
