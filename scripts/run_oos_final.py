"""ONE-SHOT final OOS evaluation (2026-11-25 -> 2026-12-25) on combined frozen shortlist. Refuses to run without valid SHA256 lock."""
import bisect
import gzip
import hashlib
import json
import math
import multiprocessing as mp
import pickle
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import hl_quant_common as QC
import hl_wave2 as W2
import run_hl_quant as RQ
from autotrader.backtest_hl import (
    MAINNET_COSTS_BPS,
    TESTNET_COSTS_BPS,
    atr_series,
    build_signal,
    default_port_cfg,
    map_htf_to_tf,
    monte_carlo_bootstrap,
    resample_1m_to_tf,
    rolling_sigma_bps,
    run_portfolio_backtest,
    summarize_trades,
    deflated_sharpe,
)

SECONDARY_EXEC = [
    ("T/T_main", "taker", 1.0, False, "mainnet"),
    ("T/T_stress", "taker", 1.0, False, "stress"),
    ("T/MT_main", "taker", 1.0, True, "mainnet"),
    ("M/T_main", "maker", 1.0, False, "mainnet"),
    ("M/MT_main", "maker", 1.0, True, "mainnet"),
    ("M0/MT_main", "maker", 0.0, True, "mainnet"),
]


def run_cell(task):
    s0, s1 = task["s_range"]
    keep = task.get("keep_trades", False)
    em_key = "_custom_exec"
    W2.EXEC_MODES[em_key] = {"entry_mode": task["entry_mode"], "maker_offset_bps": task["maker_offset_bps"], "maker_tp": task["maker_tp"]}
    if task["mode"] == "w1":
        v = dict(task["variant"], maker_tp=task["maker_tp"])
        summ, tr, _ = QC.run_single_config(
            task["spec"], v, s0, s1, cost_mode=task["cost_mode"], entry_mode=task["entry_mode"],
            maker_offset_bps=task["maker_offset_bps"], keep_trades=True,
        )
    else:
        summ, tr, _ = W2.run_wave2_variant(
            task["kind"], task["tf_ms"], task["params"], task["stop"], task["variant"], (s0, s1),
            cost_mode=task["cost_mode"], exec_mode=em_key, keep_trades=True,
        )
    return {"tag": task["tag"], "summary": summ, "trades": tr if keep else None}


def daily_series(trades, t_start_ms, t_end_ms):
    dmap = defaultdict(float)
    for t in trades or []:
        dk = datetime.fromtimestamp(t["close_t"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        dmap[dk] += t["pnl"]
    d0 = datetime.fromtimestamp(t_start_ms / 1000, tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    d1 = datetime.fromtimestamp(t_end_ms / 1000, tz=timezone.utc)
    out = []
    cur = d0
    while cur <= d1:
        out.append(round(dmap.get(cur.strftime("%Y-%m-%d"), 0.0), 6))
        cur += timedelta(days=1)
    return out


def norm_pre(s):
    if not s:
        return {}
    return {
        "n": s.get("n"), "pnl": s.get("pnl"), "pf": s.get("pf"),
        "t": s.get("t", s.get("t_stat")), "dd": s.get("dd", s.get("max_dd")),
        "halted": s.get("halted", s.get("halted_dd")), "fees": s.get("fees"),
    }


def _mc_cell(args):
    cid, trades = args
    return cid, {
        "block1": monte_carlo_bootstrap(trades, n_sims=4000, seed=777, block=1),
        "block5": monte_carlo_bootstrap(trades, n_sims=4000, seed=777, block=5),
    }


def load_native_cd(iv):
    raw = QC.load_native("main", iv)
    t_common = sorted(set.intersection(*(set(raw[c]["t"]) for c in QC.COINS)))
    iv_ms = QC.TF_MS[iv]
    t_exec = list(t_common)
    fmaps_raw = {}
    with (QC.CACHE / "hl_main_funding_all.pkl").open("rb") as f:
        fr = pickle.load(f)
        for c in QC.COINS:
            m = {}
            for k, v in fr.get(c, {}).items():
                m[(k // 3_600_000) * 3_600_000] = v
            vals = list(m.values()) or [0.0000125]
            med = statistics.median(vals)
            fmaps_raw[c] = {t: m.get(t, med) for t in t_exec if t % 3_600_000 == 0}
    cd = {}
    tf = {}
    for c in QC.COINS:
        idx = {t: i for i, t in enumerate(raw[c]["t"])}
        ix = [idx[t] for t in t_common]
        cd[c] = {
            "t": t_exec, "o": [raw[c]["o"][i] for i in ix], "h": [raw[c]["h"][i] for i in ix],
            "l": [raw[c]["l"][i] for i in ix], "c": [raw[c]["c"][i] for i in ix], "v": [raw[c]["v"][i] for i in ix],
            "funding_map": fmaps_raw[c],
        }
        tf[c] = {
            "t": t_exec, "o": cd[c]["o"], "h": cd[c]["h"], "l": cd[c]["l"], "c": cd[c]["c"], "v": cd[c]["v"],
            "close_t": [t + iv_ms for t in t_exec], "tf_ms": iv_ms,
        }
    return cd, tf, iv_ms


def run_native_candidate(c, cd, iv_ms, cost, entry_mode="taker", maker_tp=False, maker_offset_bps=1.0, start_idx=0, end_idx=None):
    v = c["variant"]
    is_w2 = c.get("mode") == "w2"
    sp = c.get("spec") or {"kind": c["kind"], "tf_ms": c["tf_ms"], "params": c["params"], "stop": c["stop"]}
    tf_ms = sp["tf_ms"]
    if tf_ms % iv_ms != 0:
        return None
    t_exec = cd["BTC"]["t"]
    n = len(t_exec)
    if end_idx is None:
        end_idx = n
    port = default_port_cfg()
    if v.get("cooldown_min") is not None:
        port["cooldown_minutes"] = float(v["cooldown_min"])
    if v.get("clusters") == "none":
        port["correlation_clusters"] = {}
        port["cluster_max_positions"] = 99
    if v.get("leverage") is not None:
        port["leverage"] = float(v["leverage"])
        port["max_leverage"] = max(port["max_leverage"], float(v["leverage"]))
    if v.get("max_open") is not None:
        port["max_open_positions"] = int(v["max_open"])
    port["watch_coins"] = list(QC.UNIVERSES.get(v.get("watch", "ALL6"), QC.UNIVERSES["ALL6"]))
    exit_cfg = {
        "tp_rr": float(v.get("tp_rr", 2.0)), "exit_on_signal_flip": bool(v.get("exit_flip", False)),
        "time_stop_1m_bars": int(v.get("time_stop", 0) or 0), "trailing_atr_mult": float(v.get("trail", 0.0) or 0.0),
        "direction": v.get("direction", "both"), "maker_tp": bool(maker_tp),
    }
    tf_map = {coin: resample_1m_to_tf(cd[coin]["t"], cd[coin]["o"], cd[coin]["h"], cd[coin]["l"], cd[coin]["c"], cd[coin]["v"], tf_ms)
              for coin in QC.COINS}
    saved_tf = {}
    if is_w2:
        for coin in QC.COINS:
            for need_ms in {tf_ms, QC.HTF_TRENDS[sp["params"]["trend_span"]][0]} if sp["params"].get("trend_span") else {tf_ms}:
                key = (coin, need_ms)
                if key not in saved_tf:
                    saved_tf[key] = QC.G["TF"].get(key)
                    QC.G["TF"][key] = resample_1m_to_tf(cd[coin]["t"], cd[coin]["o"], cd[coin]["h"], cd[coin]["l"], cd[coin]["c"], cd[coin]["v"], need_ms)
        W2._CTX_CACHE.clear()
        QC.G.pop("_XS_RANKS", None)
        QC.G.pop("_XS_SCHED", None)
    events_by_k = [None] * n
    atr_by, flip_by = {}, {}
    try:
        for coin in port["watch_coins"]:
            tf_c = tf_map[coin]
            htf_map = None
            ts = sp["params"].get("trend_span")
            if ts:
                htf_ms, span = QC.HTF_TRENDS[ts]
                htf_tf = resample_1m_to_tf(cd[coin]["t"], cd[coin]["o"], cd[coin]["h"], cd[coin]["l"], cd[coin]["c"], cd[coin]["v"], htf_ms)
                htf_map = {ts: map_htf_to_tf(tf_c["close_t"], htf_tf["close_t"], htf_tf["c"], span)}
            if is_w2:
                dirs_tf, sfr_tf, atr_tf, _ = W2.compute_signal_tf(coin, tf_ms, sp["kind"], sp["params"], sp["stop"], float(port["min_stop_bps"]))
            else:
                dirs_tf, _, atr_tf = build_signal(tf_c, sp["kind"], sp["params"], htf_map)
            st = sp["stop"]
            floor_bps = max(port["min_stop_bps"] + 0.5, float(st.get("min_bps", 30.5)))
            cap_bps = float(st.get("max_bps", 1500.0))
            sig = rolling_sigma_bps(tf_c["c"], 20) if st["mode"] == "sigma" else None
            closes = tf_c["c"]
            for j in range(len(dirs_tf)):
                d = dirs_tf[j]
                if not d:
                    continue
                sct = tf_c["close_t"][j]
                k = bisect.bisect_left(t_exec, sct)
                if k >= end_idx or k < start_idx:
                    continue
                if is_w2:
                    sf = sfr_tf[j]
                elif st["mode"] == "fixed":
                    sf = min(cap_bps, max(floor_bps, float(st["bps"]))) / 10000.0
                elif st["mode"] == "atr":
                    sf = min(cap_bps, max(floor_bps, st["mult"] * atr_tf[j] / closes[j] * 10000.0)) / 10000.0
                else:
                    sf = min(cap_bps, max(floor_bps, st.get("mult", 2.0) * sig[j])) / 10000.0
                ev = (coin, d, sf, closes[j], sct)
                if events_by_k[k] is None:
                    events_by_k[k] = [ev]
                else:
                    events_by_k[k].append(ev)
            if exit_cfg["exit_on_signal_flip"]:
                m = []
                for k_i in range(n):
                    j = bisect.bisect_right(tf_c["close_t"], t_exec[k_i]) - 1
                    m.append(dirs_tf[j] if j >= 0 else 0)
                flip_by[coin] = m
            if exit_cfg["trailing_atr_mult"] > 0:
                atr_by[coin] = [atr_tf[max(0, bisect.bisect_right(tf_c["close_t"], t) - 1)] for t in t_exec]
    finally:
        if is_w2:
            for key, val in saved_tf.items():
                if val is None:
                    QC.G["TF"].pop(key, None)
                else:
                    QC.G["TF"][key] = val
            W2._CTX_CACHE.clear()
            QC.G.pop("_XS_RANKS", None)
            QC.G.pop("_XS_SCHED", None)
    tr, meta = run_portfolio_backtest(
        cd, {}, {}, {}, atr_by, cost, port, exit_cfg=exit_cfg, start_idx=start_idx, end_idx=end_idx,
        entry_mode=entry_mode, coin_max_lev=QC.MAINNET_MAX_LEV, maker_offset_bps=maker_offset_bps,
        flip_dirs_by_1m=flip_by if exit_cfg["exit_on_signal_flip"] else None, events_override=events_by_k,
    )
    return summarize_trades(tr, meta)


def main():
    t0 = time.time()
    reg_path = QC.REPORT_DIR / "combined_oos_preregistered.json"
    sha_saved = json.loads((QC.REPORT_DIR / "combined_oos_sha256.json").read_text())["sha256"]
    assert hashlib.sha256(reg_path.read_bytes()).hexdigest() == sha_saved, "Combined OOS shortlist hash mismatch!"
    reg = json.loads(reg_path.read_text())
    cands = reg["candidates"]
    QC.init_shared()
    S = QC.G["SLICES"]
    print(f"Verified hash lock {sha_saved[:16]}. Running ONE-SHOT OOS on {len(cands)} candidates.", flush=True)

    cells = []
    for c in cands:
        base = dict(c, keep_trades=False)
        # Primary OOS (keep trades)
        cells.append({
            "tag": f"primary::{c['cid']}", "mode": c["mode"], "spec": c["spec"], "kind": c["kind"], "tf_ms": c["tf_ms"],
            "params": c["params"], "stop": c["stop"], "variant": c["variant"], "s_range": S["oos"],
            "cost_mode": "mainnet", "entry_mode": c["primary_entry_mode"],
            "maker_offset_bps": c["primary_maker_offset_bps"], "maker_tp": c["primary_maker_tp"], "keep_trades": True,
        })
        # Secondary execution matrix on OOS
        for ename, emode, mo, mtp, cmode in SECONDARY_EXEC:
            cells.append({
                "tag": f"sec::{c['cid']}::{ename}", "mode": c["mode"], "spec": c["spec"], "kind": c["kind"], "tf_ms": c["tf_ms"],
                "params": c["params"], "stop": c["stop"], "variant": c["variant"], "s_range": S["oos"],
                "cost_mode": cmode, "entry_mode": emode, "maker_offset_bps": mo, "maker_tp": mtp, "keep_trades": False,
            })
        # Full-period continuous run under primary exec for weekly stability (descriptive)
        cells.append({
            "tag": f"full::{c['cid']}", "mode": c["mode"], "spec": c["spec"], "kind": c["kind"], "tf_ms": c["tf_ms"],
            "params": c["params"], "stop": c["stop"], "variant": c["variant"], "s_range": S["full_test"],
            "cost_mode": "mainnet", "entry_mode": c["primary_entry_mode"],
            "maker_offset_bps": c["primary_maker_offset_bps"], "maker_tp": c["primary_maker_tp"], "keep_trades": True,
        })

    ctx = mp.get_context("fork")
    with ctx.Pool(10) as pool:
        results = {}
        for r in pool.imap_unordered(run_cell, cells, chunksize=1):
            results[r["tag"]] = r
        print(f"Core OOS + matrix + full-period cells done in {time.time()-t0:.0f}s ({len(results)} cells)", flush=True)

        # MC bootstrap on primary OOS trades
        mc_items = [(c["cid"], results[f"primary::{c['cid']}"]["trades"]) for c in cands if len(results[f"primary::{c['cid']}"]["trades"]) >= 5]
        mc_map = dict(pool.map(_mc_cell, mc_items, chunksize=1))

        # Random placebos: 6 geometries x 100 seeds = 600 random configs, on OOS and TRAIN, under T/T and M/MT
        templates = [
            (QC.TF_MS["5m"], 0.004, {"mode": "fixed", "bps": 60}, {"tp_rr": 2.0}),
            (QC.TF_MS["5m"], 0.004, {"mode": "fixed", "bps": 120}, {"tp_rr": 1.5}),
            (QC.TF_MS["5m"], 0.010, {"mode": "atr", "mult": 2.0}, {"tp_rr": 2.5}),
            (QC.TF_MS["5m"], 0.020, {"mode": "fixed", "bps": 50}, {"tp_rr": 2.0}),
            (QC.TF_MS["15m"], 0.015, {"mode": "fixed", "bps": 120}, {"tp_rr": 2.0}),
            (QC.TF_MS["15m"], 0.030, {"mode": "atr", "mult": 2.5}, {"tp_rr": 1.5}),
        ]
        pl_items = []
        pid = 0
        for tfms, pbar, st, ex in templates:
            for seed in range(1, 101):
                sp = {"kind": "random_placebo", "tf_ms": tfms, "params": {"seed": seed, "prob_per_bar": pbar}, "stop": st}
                vv = dict(ex, direction="both", watch="ALL6", cooldown_min=10.0, stop=st)
                pl_items.append((pid, sp, vv))
                pid += 1
        pgroups = {}
        for pid_, sp, vv in pl_items:
            pgroups.setdefault(json.dumps(sp, sort_keys=True), (sp, []))[1].append((pid_, vv))
        pl_tasks = []
        for slice_tag, sr in (("oos", S["oos"]), ("train", S["train"])):
            for em_tag, emode, mtp in (("tt", "taker", False), ("mmt", "maker", True)):
                for skey, (sp, vlist) in pgroups.items():
                    for i in range(0, len(vlist), 50):
                        chunk = [(f"{slice_tag}|{em_tag}::{pid_}", dict(v, maker_tp=mtp)) for pid_, v in vlist[i:i + 50]]
                        pl_tasks.append({
                            "spec": sp, "variants": chunk, "s_range": sr, "cost_mode": "mainnet",
                            "entry_mode": emode, "maker_offset_bps": 1.0,
                        })
        pl_res = defaultdict(dict)
        for out_list in pool.imap_unordered(QC.worker_eval_batch, pl_tasks, chunksize=1):
            for row in out_list:
                left, pid_s = row["vid"].rsplit("::", 1)
                slice_tag, em_tag = left.split("|")
                s = row["summary"]
                pl_res[f"{slice_tag}_{em_tag}"][int(pid_s)] = {"pnl": s["pnl"], "t": s["t_stat"], "n": s["n"], "max_dd": s["max_dd"]}
        print(f"Placebos (600 configs x 2 slices x 2 exec) done in {time.time()-t0:.0f}s", flush=True)

        # Plateau neighbors on TRAIN+VAL for Track A / Track M / Track A2 finalists
        nb_cells = []
        for c in cands:
            if c["track"] in ("Baseline", "W1_TrackB_diag"):
                continue
            sp0 = c["spec"]
            v0 = c["variant"]
            base_stop = sp0["stop"] if c["mode"] == "w1" else c["stop"]
            specs_nbs = []
            for fac in (0.85, 1.15):
                st = dict(base_stop)
                if st["mode"] == "fixed":
                    st["bps"] = st["bps"] * fac
                elif st["mode"] in ("atr", "sigma"):
                    st["mult"] = st.get("mult", 2.0) * fac
                if c["mode"] == "w1":
                    specs_nbs.append((f"st{fac}", sp0, st, dict(v0, stop=st), sp0["kind"], sp0["tf_ms"], sp0["params"]))
                else:
                    specs_nbs.append((f"st{fac}", None, st, v0, c["kind"], c["tf_ms"], c["params"]))
            if v0.get("tp_rr", 2.0) < 50 and not v0.get("exit_flip"):
                for dtp in (-0.4, 0.4):
                    if c["mode"] == "w1":
                        specs_nbs.append((f"tp{dtp}", sp0, base_stop, dict(v0, tp_rr=v0["tp_rr"] + dtp, stop=base_stop), sp0["kind"], sp0["tf_ms"], sp0["params"]))
                    else:
                        specs_nbs.append((f"tp{dtp}", None, base_stop, dict(v0, tp_rr=v0["tp_rr"] + dtp), c["kind"], c["tf_ms"], c["params"]))
            for lbl, nsp_w1, nst, nvv, kind, tfms, params in specs_nbs:
                nb_cells.append({
                    "tag": f"nb::{c['cid']}::{lbl}", "mode": c["mode"], "spec": (dict(nsp_w1, stop=nst) if nsp_w1 else None),
                    "kind": kind, "tf_ms": tfms, "params": params, "stop": nst, "variant": nvv,
                    "s_range": S["train_val"], "cost_mode": "mainnet", "entry_mode": c["primary_entry_mode"],
                    "maker_offset_bps": c["primary_maker_offset_bps"], "maker_tp": c["primary_maker_tp"], "keep_trades": False,
                })
        nb_out = {}
        for r in pool.imap_unordered(run_cell, nb_cells, chunksize=1):
            nb_out[r["tag"]] = r["summary"]["pnl"]
        print(f"Plateau neighbors done in {time.time()-t0:.0f}s ({len(nb_cells)} runs)", flush=True)

    # Trial SR variance & n_trials
    b_t = RQ.load_gz("stageB_train.json.gz")
    b_m = RQ.load_gz("stageB_maker_train.json.gz")
    with gzip.open(QC.REPORT_DIR / "wave2_train.json.gz", "rt") as f:
        w2_tr = [json.loads(line) for line in f if line.strip()]
    sr_d = [r["sr_ann"] / math.sqrt(365.0) for r in b_t + b_m if r.get("sr_ann") is not None]
    sr_d += [r["sr_ann"] / math.sqrt(365.0) for r in w2_tr if r.get("sr_ann") is not None]
    trial_sr_var = statistics.pvariance(sr_d) if len(sr_d) > 10 else 0.0
    n_trials = len(b_t) + len(b_m) + len(w2_tr)

    # Trial SR variance using Stage B alone (pre-Wave-2 universe) as conservative alternative
    sr_b_only = [r["sr_ann"] / math.sqrt(365.0) for r in b_t + b_m if r.get("sr_ann") is not None]
    trial_sr_var_b = statistics.pvariance(sr_b_only) if len(sr_b_only) > 10 else 0.0

    pl_stats = {}
    for k, d in pl_res.items():
        vals = [v["pnl"] for v in d.values() if v["n"] >= 20]
        if vals:
            vals_s = sorted(vals)
            pl_stats[k] = {
                "count": len(vals), "median": round(statistics.median(vals), 3),
                "p90": round(vals_s[int(len(vals) * 0.9)], 3), "p95": round(vals_s[int(len(vals) * 0.95)], 3),
                "max": round(max(vals), 3), "frac_pos": round(sum(1 for x in vals if x > 0) / len(vals), 4),
            }

    oos_t0_ms, oos_t1_ms = QC.G["TL"][S["oos"][0]], QC.G["TL"][S["oos"][1] - 1]
    full_t0_ms = QC.G["TL"][S["full_test"][0]]

    report_rows = []
    for c in cands:
        cid = c["cid"]
        prim = results[f"primary::{cid}"]["summary"]
        prim_tr = results[f"primary::{cid}"]["trades"]
        oos_dser = daily_series(prim_tr, oos_t0_ms, oos_t1_ms)
        dsr = deflated_sharpe(oos_dser, trial_sr_var, n_trials)
        sec = {}
        for ename, *_ in SECONDARY_EXEC:
            sec[ename] = results[f"sec::{cid}::{ename}"]["summary"]
        full_tr = results[f"full::{cid}"]["trades"]
        wk = defaultdict(lambda: {"pnl": 0.0, "n": 0})
        for t in full_tr:
            dk = datetime.fromtimestamp(t["close_t"] / 1000, tz=timezone.utc).strftime("%Y-W%W")
            wk[dk]["pnl"] += t["pnl"]
            wk[dk]["n"] += 1
        weekly = [{"week": k, "pnl": round(v["pnl"], 3), "n": v["n"]} for k, v in sorted(wk.items())]

        nb_pnls = [v for k, v in nb_out.items() if k.startswith(f"nb::{cid}::")]
        vals_oos_tt = [x["pnl"] for x in pl_res["oos_tt"].values() if x["n"] >= 20]
        pctl_pl_tt = round(sum(1 for x in vals_oos_tt if sec["T/T_main"]["pnl"] > x) / max(1, len(vals_oos_tt)) * 100, 2) if vals_oos_tt else None
        vals_oos_mmt = [x["pnl"] for x in pl_res["oos_mmt"].values() if x["n"] >= 20]
        pctl_pl_mmt = round(sum(1 for x in vals_oos_mmt if sec["M/MT_main"]["pnl"] > x) / max(1, len(vals_oos_mmt)) * 100, 2) if vals_oos_mmt else None
        prim_pool = vals_oos_mmt if (c["primary_entry_mode"] == "maker" and c["primary_maker_tp"]) else vals_oos_tt
        pctl_prim = round(sum(1 for x in prim_pool if prim["pnl"] > x) / max(1, len(prim_pool)) * 100, 2) if prim_pool else None

        report_rows.append({
            "cid": cid, "track": c["track"], "label": c["label"], "mode": c["mode"],
            "spec": c["spec"], "kind": c["kind"], "tf_ms": c["tf_ms"], "params": c["params"], "stop": c["stop"], "variant": c["variant"],
            "primary_exec": {"entry_mode": c["primary_entry_mode"], "maker_offset_bps": c["primary_maker_offset_bps"], "maker_tp": c["primary_maker_tp"], "label": c["exec_mode"]},
            "train_pre": norm_pre(c["train"]), "val_pre": norm_pre(c["val"]), "train_val_pre": norm_pre(c["train_val"]),
            "oos_primary": {k: prim.get(k) for k in ("n", "pnl", "gross_pnl", "fees", "funding", "win_rate", "pf", "exp_per_trade", "exp_bps_notional", "t_stat", "max_dd", "halted_dd", "daily_lockouts", "by_coin", "by_reason")},
            "oos_secondary": {k: {kk: s.get(kk) for kk in ("n", "pnl", "pf", "win_rate", "t_stat", "max_dd", "fees", "halted_dd")} for k, s in sec.items()},
            "mc_oos": mc_map.get(cid), "dsr_oos": dsr,
            "plateau": {
                "n_neighbors": len(nb_pnls),
                "median_neighbor_tv_pnl": round(statistics.median(nb_pnls), 3) if nb_pnls else None,
                "min_neighbor_tv_pnl": round(min(nb_pnls), 3) if nb_pnls else None,
                "frac_neighbors_pos_tv": round(sum(1 for x in nb_pnls if x > 0) / len(nb_pnls), 3) if nb_pnls else None,
            },
            "pct_vs_oos_placebo_tt": pctl_pl_tt, "pct_vs_oos_placebo_mmt": pctl_pl_mmt,
            "pct_primary_vs_matching_placebo": pctl_prim,
            "weekly_full_period": weekly,
        })
    RQ.save_json("final_oos_report.json", report_rows)
    RQ.save_json("final_placebos.json", {"stats": pl_stats, "raw": pl_res, "n_trials_total": n_trials, "trial_sr_var": trial_sr_var})

    # Native HL mainnet cross-check on W1 candidates: signals on exact sp['tf_ms'] resampled from native bars,
    # executed at native bar opens; reported on full native window AND pure-OOS subwindows. None when signal tf < exec tf.
    native_rows = []
    cd15, _tf15_unused, iv15 = load_native_cd("15m")
    cd5, _tf5_unused, iv5 = load_native_cd("5m")
    oos_start_ms = QC.G["TL"][S["oos"][0]]
    s15_oos = bisect.bisect_left(cd15["BTC"]["t"], oos_start_ms)
    s5_oos = bisect.bisect_left(cd5["BTC"]["t"], oos_start_ms)
    iso_z = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()
    wins = {
        "native15_full_window": [iso_z(cd15["BTC"]["t"][0]), iso_z(cd15["BTC"]["t"][-1])],
        "native15_oos_window": [iso_z(cd15["BTC"]["t"][s15_oos]), iso_z(cd15["BTC"]["t"][-1])],
        "native5_oos_tail_window": [iso_z(cd5["BTC"]["t"][s5_oos]), iso_z(cd5["BTC"]["t"][-1])],
        "note": "None means candidate signal tf_ms is finer than native execution bar interval (cannot reconstruct exact signals from coarser native bars).",
    }
    pk = lambda s: ({k: s.get(k) for k in ("n", "pnl", "pf", "t_stat", "max_dd", "fees")} if s is not None else None)
    for c in cands:
        tf_c_ms = c["spec"]["tf_ms"] if c["mode"] == "w1" else c["tf_ms"]
        m15_full = run_native_candidate(c, cd15, iv15, MAINNET_COSTS_BPS, entry_mode=c["primary_entry_mode"], maker_tp=c["primary_maker_tp"], maker_offset_bps=c["primary_maker_offset_bps"])
        m15_oos = run_native_candidate(c, cd15, iv15, MAINNET_COSTS_BPS, entry_mode=c["primary_entry_mode"], maker_tp=c["primary_maker_tp"], maker_offset_bps=c["primary_maker_offset_bps"], start_idx=s15_oos)
        m15_oos_mmt = run_native_candidate(c, cd15, iv15, MAINNET_COSTS_BPS, entry_mode="maker", maker_tp=True, maker_offset_bps=1.0, start_idx=s15_oos)
        m5_oos = run_native_candidate(c, cd5, iv5, MAINNET_COSTS_BPS, entry_mode=c["primary_entry_mode"], maker_tp=c["primary_maker_tp"], maker_offset_bps=c["primary_maker_offset_bps"], start_idx=s5_oos)
        native_rows.append({
            "cid": c["cid"], "label": c["label"], "tf_ms": tf_c_ms,
            "windows": wins,
            "native15_full_primary": pk(m15_full),
            "native15_oos_primary": pk(m15_oos),
            "native15_oos_mmt": pk(m15_oos_mmt),
            "native5_oos_tail_primary": pk(m5_oos),
        })
    RQ.save_json("final_native_crosscheck.json", native_rows)
    print(f"Native HL crosscheck done in {time.time()-t0:.0f}s ({len(native_rows)} W1 candidates). ALL OOS ANALYTICS COMPLETE.", flush=True)

    # Concise console summary
    print("\n=== OOS SUMMARY (sorted by primary OOS PnL) ===")
    for r in sorted(report_rows, key=lambda x: -(x["oos_primary"]["pnl"] or -1e9))[:25]:
        o = r["oos_primary"]
        print(f"{r['cid']:7s} {r['track'][:12]:12s} | OOS pnl ${o['pnl']:7.2f} n={o['n']:3d} pf={o['pf']} t={o['t_stat']} dd=${o['max_dd']} | M/MT ${r['oos_secondary']['M/MT_main']['pnl']:7.2f} | stress ${r['oos_secondary']['T/T_stress']['pnl']:7.2f} | {r['label'][:60]}")


if __name__ == "__main__":
    main()
