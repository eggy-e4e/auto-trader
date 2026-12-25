"""Exhaustive HL quant research campaign: Stage A-E with frozen pre-registered OOS."""
import argparse
import gzip
import hashlib
import json
import math
import multiprocessing as mp
import random
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import hl_quant_common as QC
from autotrader.backtest_hl import (
    deflated_sharpe,
    forward_return_curve,
    monte_carlo_bootstrap,
)
from autotrader.live_hl_testnet import ema_series


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def compact_row(row):
    s = row["summary"]
    return {
        "vid": row["vid"], "label": row["label"],
        "spec": row["spec"], "variant": row["variant"],
        "n": s["n"], "pnl": s["pnl"], "gross": s["gross_pnl"], "fees": s["fees"], "funding": s["funding"],
        "pf": s["pf"], "wr": s["win_rate"], "exp": s["exp_per_trade"], "exp_bps": s["exp_bps_notional"],
        "t": s["t_stat"], "dd": s["max_dd"], "sr_ann": s["daily_sharpe"], "halted": s["halted_dd"],
        "lockouts": s["daily_lockouts"], "avg_hold": s["avg_hold_min"],
    }


def save_json(name, obj):
    p = QC.REPORT_DIR / name
    tmp = p.with_suffix(p.suffix + ".tmp")
    with tmp.open("w") as f:
        json.dump(obj, f, indent=2)
    tmp.replace(p)
    return p


def save_gz(name, rows):
    p = QC.REPORT_DIR / name
    with gzip.open(p, "wt", compresslevel=4) as f:
        for r in rows:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")
    return p


def load_gz(name):
    with gzip.open(QC.REPORT_DIR / name, "rt") as f:
        return [json.loads(line) for line in f if line.strip()]


def build_stage_b_specs():
    specs = []
    filters_trend = [
        {}, {"trend_span": "1h50"}, {"trend_span": "1h200"},
        {"min_adx": 20}, {"trend_span": "1h200", "min_adx": 20},
    ]
    filters_mr = [{}, {"trend_span": "1h200"}]

    for tf_min, pairs in [
        (1, [(5, 20), (12, 48), (20, 100)]),
        (5, [(5, 20), (9, 21), (12, 48), (20, 100)]),
        (15, [(5, 20), (12, 48), (20, 100), (50, 200)]),
        (60, [(9, 21), (12, 48), (20, 100), (50, 200)]),
    ]:
        for fast, slow in pairs:
            for flt in filters_trend:
                tf_label = "1h" if tf_min == 60 else f"{tf_min}m"
                specs.append((QC.TF_MS[tf_label], "ema_cross", {"fast": fast, "slow": slow, **flt}, "trend"))

    for tf_ms in (QC.TF_MS["5m"], QC.TF_MS["15m"], QC.TF_MS["1h"]):
        for params in ({"fast": 12, "slow": 26, "sig_span": 9}, {"fast": 8, "slow": 21, "sig_span": 5}):
            for flt in ({"trend_span": "1h200"}, {}):
                specs.append((tf_ms, "macd_cross", {**params, **flt}, "trend"))
        for lb in (20, 40, 96):
            for flt in ({"trend_span": "1h200"}, {}):
                specs.append((tf_ms, "donchian", {"lookback": lb, **flt}, "trend"))

    for tf_ms in (QC.TF_MS["1m"], QC.TF_MS["5m"], QC.TF_MS["15m"]):
        for rp, lo, hi in ((2, 10, 90), (7, 20, 80), (7, 30, 70), (14, 30, 70)):
            for flt in filters_mr:
                specs.append((tf_ms, "rsi_mr", {"rsi_period": rp, "rsi_low": lo, "rsi_high": hi, **flt}, "mr"))
    for tf_ms in (QC.TF_MS["5m"], QC.TF_MS["15m"], QC.TF_MS["1h"]):
        for zin in (1.5, 2.0, 2.5):
            for flt in filters_mr:
                specs.append((tf_ms, "bollinger_mr", {"z_period": 20, "z_entry": zin, **flt}, "mr"))
    return specs


def variants_for_spec(spec_idx, family, tf_ms):
    out = []
    if family == "trend":
        stops = [
            {"mode": "fixed", "bps": 50}, {"mode": "fixed", "bps": 100}, {"mode": "fixed", "bps": 200},
            {"mode": "atr", "mult": 1.5}, {"mode": "atr", "mult": 3.0},
        ]
        exits = [
            [{"tp_rr": 1.5}, {"tp_rr": 2.5}, {"tp_rr": 99.0, "exit_flip": True}, {"tp_rr": 99.0, "trail": 3.0}]
            for _ in range(len(stops))
        ]
        for si, st in enumerate(stops):
            for ex in exits[si]:
                for direction in ("both", "long", "short"):
                    for watch in ("ALL6", "MAJ3"):
                        v = dict(ex, direction=direction, watch=watch, stop=st, cooldown_min=(0 if ex.get("exit_flip") else 10.0))
                        if spec_idx % 2 == 1:
                            v["clusters"] = "none"
                        out.append(v)
    else:
        stops = [
            {"mode": "fixed", "bps": 40}, {"mode": "fixed", "bps": 80},
            {"mode": "fixed", "bps": 150}, {"mode": "atr", "mult": 2.0},
        ]
        exits_per_stop = [
            {"tp_rr": 1.0}, {"tp_rr": 1.5},
            {"tp_rr": 2.0, "time_stop": 60}, {"tp_rr": 2.0, "time_stop": 240},
        ]
        for st in stops:
            for ex in exits_per_stop:
                for direction in ("both", "long", "short"):
                    for watch in ("ALL6", "MAJ3"):
                        v = dict(ex, direction=direction, watch=watch, stop=st, cooldown_min=10.0)
                        if spec_idx % 2 == 1:
                            v["clusters"] = "none"
                        out.append(v)
    return out


def stage_a(pool):
    print("\n=== STAGE A: Decomposition, horizons, MFE/MAE & cost ablation ===", flush=True)
    t0 = time.time()
    tl = QC.G["TL"]
    S = QC.G["SLICES"]
    bspec, bvar = QC.make_baseline_spec_variant()

    # 1. Live baseline cost ablation across slices
    ablation = {}
    for slice_name in ("train", "val", "train_val", "oos", "full_test"):
        s0, s1 = S[slice_name]
        ablation[slice_name] = {}
        for cm in ("zero", "fees_only", "mainnet", "stress"):
            summ, _, meta = QC.run_single_config(bspec, bvar, s0, s1, cost_mode=cm, keep_trades=True)
            ablation[slice_name][cm] = {
                k: summ[k] for k in ("n", "pnl", "gross_pnl", "fees", "funding", "win_rate", "pf", "exp_per_trade", "max_dd", "halted_dd", "daily_lockouts")
            }
        # Also native maker entry on baseline
        summ_m, _, _ = QC.run_single_config(bspec, bvar, s0, s1, cost_mode="mainnet", entry_mode="maker", maker_offset_bps=1.0, keep_trades=True)
        ablation[slice_name]["mainnet_maker_entry"] = {k: summ_m[k] for k in ("n", "pnl", "win_rate", "pf", "exp_per_trade", "max_dd", "halted_dd")}
    save_json("stageA_baseline_ablation.json", ablation)
    print(f"Baseline TRAIN mainnet: {ablation['train']['mainnet']}", flush=True)
    print(f"Baseline VAL   mainnet: {ablation['val']['mainnet']}", flush=True)

    # 2. Forward return horizon curves on TRAIN (and OOS separately for descriptive comparison only, NOT selection)
    horizons = [5, 15, 30, 60, 120, 240, 720, 1440]
    probe_signals = [
        ("1m", "ema_cross", {"fast": 12, "slow": 48}),
        ("5m", "ema_cross", {"fast": 12, "slow": 48}),
        ("15m", "ema_cross", {"fast": 12, "slow": 48}),
        ("15m", "ema_cross", {"fast": 20, "slow": 100}),
        ("1h", "ema_cross", {"fast": 20, "slow": 100}),
        ("15m", "donchian", {"lookback": 40}),
        ("1h", "donchian", {"lookback": 40}),
        ("5m", "rsi_mr", {"rsi_period": 7, "rsi_low": 30, "rsi_high": 70}),
        ("15m", "rsi_mr", {"rsi_period": 7, "rsi_low": 20, "rsi_high": 80}),
        ("15m", "bollinger_mr", {"z_period": 20, "z_entry": 2.0}),
    ]
    fwd = {"train": {}, "oos": {}}
    t_arr = QC.G["TL"]
    tr_start_ms, tr_end_ms = tl[S["train"][0]], tl[S["train"][1]]
    oo_start_ms, oo_end_ms = tl[S["oos"][0]], tl[S["oos"][1] - 1]
    for tf_label, kind, params in probe_signals:
        tf_ms = QC.TF_MS[tf_label]
        tf = QC.G["TF"][("BTC", tf_ms)]
        for direction_mode in ("both", "long", "short"):
            key = QC.spec_label(kind, tf_ms // 60_000, params) + f"|{direction_mode}"
            fwd["train"][key] = {}
            fwd["oos"][key] = {}
            for coin in QC.COINS:
                dirs_tf = QC.get_signal(coin, tf_ms, kind, params)[0]
                ct_list = tf["close_t"]
                sigs_tr = [(ct_list[i], d) for i, d in enumerate(dirs_tf)
                           if d and tr_start_ms <= ct_list[i] < tr_end_ms and (direction_mode == "both" or (direction_mode == "long" and d == 1) or (direction_mode == "short" and d == -1))]
                sigs_oo = [(ct_list[i], d) for i, d in enumerate(dirs_tf)
                           if d and oo_start_ms <= ct_list[i] < oo_end_ms and (direction_mode == "both" or (direction_mode == "long" and d == 1) or (direction_mode == "short" and d == -1))]
                fwd["train"][key][coin] = forward_return_curve(QC.G["CD"][coin], sigs_tr, horizons)
                fwd["oos"][key][coin] = forward_return_curve(QC.G["CD"][coin], sigs_oo, horizons)
    save_json("stageA_forward_returns.json", fwd)

    # 3. Baseline stop geometry & TP/RR counterfactuals on TRAIN + VAL (TRAIN selection, VAL check)
    stop_grid = []
    for st in [
        {"mode": "fixed", "bps": 30.5}, {"mode": "fixed", "bps": 60}, {"mode": "fixed", "bps": 120},
        {"mode": "fixed", "bps": 250}, {"mode": "fixed", "bps": 400},
        {"mode": "sigma", "mult": 1.0, "min_bps": 30.5, "max_bps": 150.0},
        {"mode": "sigma", "mult": 2.0, "min_bps": 30.5, "max_bps": 150.0},
        {"mode": "sigma", "mult": 3.0, "min_bps": 30.5, "max_bps": 300.0},
        {"mode": "atr", "mult": 1.0}, {"mode": "atr", "mult": 2.0}, {"mode": "atr", "mult": 3.0},
    ]:
        for tp_rr, extra in [(1.0, {}), (2.0, {}), (3.0, {}), (2.0, {"time_stop": 240}), (99.0, {"exit_flip": True})]:
            stop_grid.append((st, dict(bvar, tp_rr=tp_rr, **extra)))
    tasks = []
    for i, (st, v) in enumerate(stop_grid):
        sp = {**bspec, "stop": st}
        for sl in ("train", "val"):
            tasks.append({"spec": sp, "variants": [(i, v)], "s_range": S[sl], "slice": sl})
    flat_results = []
    for chunk in pool.map(_run_individual_task, tasks, chunksize=4):
        flat_results.extend(chunk)
    baseline_counterfactuals = []
    indexed = {(r["tag"], r["vid"]): r["summary"] for r in flat_results}
    for i, (st, v) in enumerate(stop_grid):
        baseline_counterfactuals.append({
            "stop": st, "variant": v,
            "train": indexed.get(("train", i)), "val": indexed.get(("val", i)),
        })
    save_json("stageA_baseline_counterfactuals.json", baseline_counterfactuals)

    # 4. Premature stop analysis on TRAIN baseline trades: how often SL hits then TP level reached within 4h
    _, tr_b, _ = QC.run_single_config(bspec, bvar, S["train"][0], S["train"][1], keep_trades=True)
    sl_trades = [t for t in tr_b if t["reason"] == "stop_loss"]
    c_arr = {c: QC.G["CD"][c]["c"] for c in QC.COINS}
    h_arr = {c: QC.G["CD"][c]["h"] for c in QC.COINS}
    l_arr = {c: QC.G["CD"][c]["l"] for c in QC.COINS}
    t_arr_map = {t: i for i, t in enumerate(tl)}
    rec_tp_120, rec_tp_240 = 0, 0
    for t in sl_trades:
        c = t["coin"]
        sgn = 1 if t["side"] == "BUY" else -1
        i0 = t_arr_map.get(t["close_t"])
        if i0 is None:
            continue
        tp_px = t["tp_price"]
        m120 = h_arr[c][i0 + 1:min(len(tl), i0 + 121)] if sgn == 1 else l_arr[c][i0 + 1:min(len(tl), i0 + 121)]
        m240 = h_arr[c][i0 + 1:min(len(tl), i0 + 241)] if sgn == 1 else l_arr[c][i0 + 1:min(len(tl), i0 + 241)]
        if m120 and ((sgn == 1 and max(m120) >= tp_px) or (sgn == -1 and min(m120) <= tp_px)):
            rec_tp_120 += 1
        if m240 and ((sgn == 1 and max(m240) >= tp_px) or (sgn == -1 and min(m240) <= tp_px)):
            rec_tp_240 += 1
    premature = {
        "sl_count_train": len(sl_trades), "total_trades_train": len(tr_b),
        "sl_hit_original_tp_within_120m_pct": round(rec_tp_120 / len(sl_trades) * 100, 2) if sl_trades else None,
        "sl_hit_original_tp_within_240m_pct": round(rec_tp_240 / len(sl_trades) * 100, 2) if sl_trades else None,
        "baseline_train_by_reason": {k: v for k, v in QC.summarize_trades(tr_b, {}).get("by_reason", {}).items()},
        "baseline_train_by_coin": {k: v for k, v in QC.summarize_trades(tr_b, {}).get("by_coin", {}).items()},
    }
    save_json("stageA_premature_stops.json", premature)
    print(f"Premature stops: {premature}", flush=True)
    print(f"Stage A done in {time.time()-t0:.1f}s", flush=True)
    return ablation


def _run_individual_task(task):
    out = []
    for vid, v in task["variants"]:
        summ = QC.run_single_config(task["spec"], v, task["s_range"][0], task["s_range"][1],
                                    cost_mode=task.get("cost_mode", "mainnet"), entry_mode=task.get("entry_mode", "taker"),
                                    maker_offset_bps=task.get("maker_offset_bps", 1.0))
        out.append({"tag": task.get("slice"), "vid": vid, "summary": summ})
    return out


def stage_b(pool):
    print("\n=== STAGE B: Broad TRAIN-only parameter sweep (Sep 1 - Oct 25, 54d) ===", flush=True)
    t0 = time.time()
    raw_specs = build_stage_b_specs()
    jobs = []
    meta_rows = []
    vid_counter = 0
    for si, (tf_ms, kind, params, fam) in enumerate(raw_specs):
        spec = {"kind": kind, "tf_ms": tf_ms, "params": params, "stop": {"mode": "fixed", "bps": 50}}
        vs = variants_for_spec(si, fam, tf_ms)
        for v in vs:
            v["stop"] = v.pop("stop")
            spec_v = dict(spec, stop=v["stop"])
            meta_rows.append((vid_counter, spec_v, v))
            vid_counter += 1
        # batch by 30 variants per job with spec per variant embedded via distinct spec? group by stop so spec fixed per batch
    # Group jobs by (spec without stop, stop) so worker shares signal cache cleanly
    batch_map = {}
    for vid, sp, v in meta_rows:
        skey = json.dumps({"k": sp["kind"], "t": sp["tf_ms"], "p": sp["params"], "s": sp["stop"]}, sort_keys=True)
        bkey = (skey, v.get("exit_flip", False), v.get("trail", 0.0) > 0)
        batch_map.setdefault(bkey, (sp, []))[1].append((vid, v))

    s_range = QC.G["SLICES"]["train"]
    tasks_taker = []
    tasks_maker = []
    for bkey, (sp, vlist) in batch_map.items():
        # chunk vlist into batches of 40 to balance pool
        for i in range(0, len(vlist), 40):
            chunk = vlist[i:i + 40]
            tasks_taker.append({"spec": sp, "variants": chunk, "s_range": s_range, "cost_mode": "mainnet", "entry_mode": "taker"})
            # ~20% deterministic sample for maker-entry track on TRAIN
            mk_chunk = [cv for cv in chunk if cv[0] % 5 == 0]
            if mk_chunk:
                tasks_maker.append({"spec": sp, "variants": mk_chunk, "s_range": s_range, "cost_mode": "mainnet", "entry_mode": "maker", "maker_offset_bps": 1.0})

    total_taker = sum(len(t["variants"]) for t in tasks_taker)
    total_maker = sum(len(t["variants"]) for t in tasks_maker)
    print(f"TRAIN taker configs: {total_taker}, maker-entry configs: {total_maker}, tasks: {len(tasks_taker)}", flush=True)

    results_taker = []
    done = 0
    for res_list in pool.imap_unordered(QC.worker_eval_batch, tasks_taker, chunksize=1):
        for row in res_list:
            results_taker.append(compact_row(row))
        done += 1
        if done % 100 == 0 or done == len(tasks_taker):
            print(f"  taker sweep {done}/{len(tasks_taker)} tasks ({len(results_taker)} configs) in {time.time()-t0:.0f}s", flush=True)
    save_gz("stageB_train.json.gz", results_taker)

    results_maker = []
    for res_list in pool.imap_unordered(QC.worker_eval_batch, tasks_maker, chunksize=1):
        for row in res_list:
            results_maker.append(compact_row(row))
    save_gz("stageB_maker_train.json.gz", results_maker)
    save_json("stageB_manifest.json", {
        "n_taker_train": len(results_taker), "n_maker_train": len(results_maker),
        "train_range_utc": [iso(QC.G["TL"][s_range[0]]), iso(QC.G["TL"][s_range[1] - 1])],
        "n_unique_specs": len(raw_specs), "elapsed_sec": round(time.time() - t0, 1),
    })
    pos = [r for r in results_taker if r["pnl"] > 0]
    pos_n40 = [r for r in pos if r["n"] >= 40]
    print(f"TRAIN summary: {len(results_taker)} configs; positive PnL: {len(pos)} ({len(pos)/len(results_taker)*100:.1f}%); positive & n>=40: {len(pos_n40)}; unhalted & n>=40 & pnl>0: {len([r for r in pos_n40 if not r['halted']])}", flush=True)
    top = sorted(results_taker, key=lambda r: r["t"], reverse=True)[:10]
    for r in top:
        print(f"  top TRAIN t={r['t']:.2f} pnl=${r['pnl']:.2f} n={r['n']} pf={r['pf']} dd=${r['dd']:.1f} :: {r['label']}", flush=True)
    print(f"Stage B done in {time.time()-t0:.1f}s", flush=True)
    return results_taker, results_maker


def stage_c(pool):
    print("\n=== STAGE C: Validation on VAL (Oct 25 - Nov 25) & TRAIN+VAL, freeze OOS shortlist ===", flush=True)
    t0 = time.time()
    rows = load_gz("stageB_train.json.gz")
    S = QC.G["SLICES"]

    # Build validation candidate pool from TRAIN ONLY
    elig40 = [r for r in rows if r["n"] >= 40 and r["pnl"] > 0 and not r["halted"]]
    top_t = sorted(elig40, key=lambda r: r["t"], reverse=True)[:600]
    top_pf = sorted([r for r in rows if r["n"] >= 50 and r["pnl"] > 0 and not r["halted"]], key=lambda r: r["pf"], reverse=True)[:250]
    fam_picked = []
    counts = Counter()
    for r in sorted(rows, key=lambda r: r["t"], reverse=True):
        if r["n"] >= 25 and r["pnl"] > 0 and not r["halted"]:
            fk = (r["spec"]["kind"], r["spec"]["tf_ms"])
            if counts[fk] < 5:
                fam_picked.append(r)
                counts[fk] += 1

    val_pool_map = {}
    for r in top_t + top_pf + fam_picked:
        val_pool_map[r["vid"]] = {"spec": r["spec"], "variant": r["variant"]}
    val_items = sorted(val_pool_map.items())
    print(f"Validation pool size (TRAIN-selected): {len(val_items)}", flush=True)

    return _stage_c_body(pool, val_items, S, t0)


def _stage_c_body(pool, val_items, S, t0):
    grouped = {}
    for vid, sv in val_items:
        skey = json.dumps(sv["spec"], sort_keys=True)
        grouped.setdefault(skey, (sv["spec"], []))[1].append((vid, sv["variant"]))
    tagged = []
    for tag, sname in (("val", "val"), ("train_val", "train_val")):
        for skey, (sp, vlist) in grouped.items():
            for i in range(0, len(vlist), 30):
                chunk = vlist[i:i + 30]
                tagged.append((tag, {"spec": sp, "variants": chunk, "s_range": S[sname], "cost_mode": "mainnet", "entry_mode": "taker"}))
    # serialize tagged tasks with marker inside vid string to avoid extra fields
    enc_tasks = []
    for tag, task in tagged:
        enc = dict(task)
        enc["variants"] = [(f"{tag}::{vid}", v) for vid, v in task["variants"]]
        enc_tasks.append(enc)
    by_vid = {}
    for out_list in pool.imap_unordered(QC.worker_eval_batch, enc_tasks, chunksize=1):
        for row in out_list:
            tag, vid_s = row["vid"].split("::", 1)
            by_vid.setdefault(int(vid_s), {})[tag] = row["summary"]

    vset = {vid for vid, _ in val_items}
    train_map = {r["vid"]: r for r in load_gz("stageB_train.json.gz") if r["vid"] in vset}
    merged = []
    for vid, sv in val_items:
        tr = train_map.get(vid)
        va = by_vid.get(vid, {}).get("val")
        tv = by_vid.get(vid, {}).get("train_val")
        if not (tr and va and tv):
            continue
        merged.append({
            "vid": vid, "spec": sv["spec"], "variant": sv["variant"],
            "label": QC.spec_label(sv["spec"]["kind"], sv["spec"]["tf_ms"] // 60_000, sv["spec"]["params"]) + " :: " + QC.variant_label(sv["variant"]),
            "train": tr, "val": compact_row({"vid": vid, "label": "", "spec": sv["spec"], "variant": sv["variant"], "summary": va}),
            "train_val": compact_row({"vid": vid, "label": "", "spec": sv["spec"], "variant": sv["variant"], "summary": tv}),
        })
    save_json("stageC_merged_val.json", merged)

    # PRE-REGISTERED OOS SELECTION RULE (frozen before touching OOS):
    # Track A (primary): positive in BOTH train & val, n_tr>=40, n_val>=25, unhalted train_val, max_dd_tv <= 24,
    #   score = min(t_train, t_val), max 4 per (kind, tf_ms) family, up to 25 finalists.
    # Track B (benchmark diagnostic): top 10 by t_train among same unhalted/n requirements regardless of val sign.
    elig = [m for m in merged if m["train"]["n"] >= 40 and m["val"]["n"] >= 25 and m["train"]["pnl"] > 0 and m["val"]["pnl"] > 0
            and not m["train_val"]["halted"] and m["train_val"]["dd"] <= 24.0]
    elig.sort(key=lambda m: (min(m["train"]["t"], m["val"]["t"]), m["train_val"]["t"]), reverse=True)
    finalists = []
    fc = Counter()
    for m in elig:
        fk = (m["spec"]["kind"], m["spec"]["tf_ms"])
        if fc[fk] < 4:
            finalists.append(m)
            fc[fk] += 1
        if len(finalists) >= 25:
            break

    track_b = []
    b_sorted = sorted([m for m in merged if m["train"]["n"] >= 40 and not m["train"]["halted"] and m["train"]["pnl"] > 0],
                      key=lambda m: m["train"]["t"], reverse=True)
    finalists_vids = {m["vid"] for m in finalists}
    for m in b_sorted:
        if m["vid"] not in finalists_vids:
            track_b.append(m)
        if len(track_b) >= 10:
            break

    pre_reg = {
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "selection_rule": "Track A: pnl_train>0 & pnl_val>0, n_train>=40, n_val>=25, unhalted TRAIN+VAL, max_dd_tv<=$24, rank by min(t_train,t_val), max 4 per (kind,tf_ms), top 25. Track B diagnostic: top 10 TRAIN t-stat not already in Track A.",
        "oos_range_utc": [iso(QC.G["TL"][S["oos"][0]]), iso(QC.G["TL"][S["oos"][1] - 1])],
        "n_eligible_trackA": len(elig),
        "trackA_finalists": [{k: m[k] for k in ("vid", "spec", "variant", "label", "train", "val", "train_val")} for m in finalists],
        "trackB_diagnostic": [{k: m[k] for k in ("vid", "spec", "variant", "label", "train", "val", "train_val")} for m in track_b],
    }
    p = save_json("shortlist_preregistered.json", pre_reg)
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    save_json("shortlist_sha256.json", {"sha256": digest})
    print(f"Eligible Track A: {len(elig)} / {len(merged)} validated configs -> {len(finalists)} OOS finalists (hash {digest[:16]}...)", flush=True)
    for m in finalists[:15]:
        print(f"  FA {m['label'][:95]} | tr pnl ${m['train']['pnl']:.2f} (t={m['train']['t']:.2f}, n={m['train']['n']}) | val pnl ${m['val']['pnl']:.2f} (t={m['val']['t']:.2f}, n={m['val']['n']})", flush=True)
    print(f"Stage C done in {time.time()-t0:.1f}s", flush=True)
    return pre_reg


def stage_d(pool):
    print("\n=== STAGE D: ONE-SHOT OOS evaluation (Nov 25 - Dec 25), MC bootstrap, DSR, placebos, stress & maker ===", flush=True)
    t0 = time.time()
    p = QC.REPORT_DIR / "shortlist_preregistered.json"
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    saved_digest = json.loads((QC.REPORT_DIR / "shortlist_sha256.json").read_text())["sha256"]
    if digest != saved_digest:
        raise RuntimeError(f"Pre-registered shortlist hash mismatch! {digest} != {saved_digest}")
    pre_reg = json.loads(p.read_text())
    S = QC.G["SLICES"]
    oos_range = S["oos"]
    tv_range = S["train_val"]

    all_cands = list(pre_reg["trackA_finalists"]) + list(pre_reg["trackB_diagnostic"])
    bspec, bvar = QC.make_baseline_spec_variant()
    all_cands.append({"vid": -1, "spec": bspec, "variant": bvar, "label": "LIVE_BASELINE_EMA12/48@1m"})

    # Run OOS (mainnet costs) and TRAIN_VAL (mainnet costs for DSR context) in parallel
    tasks_oos = []
    grouped = {}
    for m in all_cands:
        skey = json.dumps(m["spec"], sort_keys=True)
        grouped.setdefault(skey, (m["spec"], []))[1].append((m["vid"], m["variant"]))
    for skey, (sp, vlist) in grouped.items():
        for i in range(0, len(vlist), 20):
            chunk = vlist[i:i + 20]
            tasks_oos.append({"spec": sp, "variants": chunk, "s_range": oos_range, "cost_mode": "mainnet", "entry_mode": "taker", "keep_trades": True})
    oos_full = {}
    for out_list in pool.imap_unordered(_keep_trades_worker, tasks_oos, chunksize=1):
        for item in out_list:
            oos_full[item["vid"]] = item

    # Robustness runs: stress costs, maker entry (offsets 0 and 2 bps), native baseline on TRAIN+VAL for DSR
    rob_tasks = []
    for skey, (sp, vlist) in grouped.items():
        for i in range(0, len(vlist), 20):
            chunk = vlist[i:i + 20]
            rob_tasks.append(("stress", {"spec": sp, "variants": chunk, "s_range": oos_range, "cost_mode": "stress", "entry_mode": "taker", "keep_trades": False}))
            rob_tasks.append(("maker0", {"spec": sp, "variants": chunk, "s_range": oos_range, "cost_mode": "mainnet", "entry_mode": "maker", "maker_offset_bps": 0.0, "keep_trades": False}))
            rob_tasks.append(("maker2", {"spec": sp, "variants": chunk, "s_range": oos_range, "cost_mode": "mainnet", "entry_mode": "maker", "maker_offset_bps": 2.0, "keep_trades": False}))
            rob_tasks.append(("tv_main", {"spec": sp, "variants": chunk, "s_range": tv_range, "cost_mode": "mainnet", "entry_mode": "taker", "keep_trades": True}))
    enc_rob = []
    for tag, task in rob_tasks:
        enc = dict(task)
        enc["variants"] = [(f"{tag}::{vid}", v) for vid, v in task["variants"]]
        enc_rob.append(enc)
    rob_summ = {}
    tv_full = {}
    for out_list in pool.imap_unordered(_keep_trades_worker, enc_rob, chunksize=1):
        for item in out_list:
            tag, vid_s = item["vid"].split("::", 1) if isinstance(item["vid"], str) else (None, None)
            if tag is None:
                continue
            vid = int(vid_s)
            if tag == "tv_main":
                tv_full[vid] = item
            else:
                rob_summ.setdefault(vid, {})[tag] = item["summary"]

    # Trial cross-sectional SR variance from Stage B for DSR
    b_rows = load_gz("stageB_train.json.gz")
    sr_d_vals = [r["sr_ann"] / math.sqrt(365.0) for r in b_rows if r.get("sr_ann") is not None]
    trial_sr_var = statistics.pvariance(sr_d_vals) if len(sr_d_vals) > 10 else 0.0
    n_trials = len(b_rows)

    # Monte Carlo block bootstrap on OOS trades (parallel)
    mc_items = [(vid, item["trades"]) for vid, item in oos_full.items()]
    mc_out = pool.map(_mc_worker, mc_items, chunksize=1)
    mc_map = dict(zip([x[0] for x in mc_out], [x[1] for x in mc_out]))

    # Random placebos: 450 random-entry configs on OOS and TRAIN (same seeds), multiple geometries & frequencies
    placebo_variants = []
    seeds = range(1, 151)
    templates = [
        (0.004, {"mode": "fixed", "bps": 60}, {"tp_rr": 2.0}),
        (0.004, {"mode": "fixed", "bps": 120}, {"tp_rr": 1.5}),
        (0.010, {"mode": "atr", "mult": 2.0}, {"tp_rr": 2.5}),
        (0.020, {"mode": "fixed", "bps": 50}, {"tp_rr": 2.0}),
    ]
    pid = 0
    for pbar, st, ex in templates:
        for seed in seeds:
            sp = {"kind": "random_placebo", "tf_ms": QC.TF_MS["5m"], "params": {"seed": seed, "prob_per_bar": pbar}, "stop": st}
            vv = dict(ex, direction="both", watch="ALL6", cooldown_min=10.0, **({"time_stop": ex["time_stop"]} if "time_stop" in ex else {}))
            placebo_variants.append((pid, sp, vv))
            pid += 1

    # Group placebos by (params, stop) -> same spec per batch
    pgroups = {}
    for pid_, sp, vv in placebo_variants:
        key = json.dumps(sp, sort_keys=True)
        pgroups.setdefault(key, (sp, []))[1].append((pid_, vv))
    pl_tasks = []
    for tag, sr in (("oos", oos_range), ("train", S["train"])):
        for skey, (sp, vlist) in pgroups.items():
            for i in range(0, len(vlist), 50):
                chunk = vlist[i:i + 50]
                pl_tasks.append((tag, {"spec": sp, "variants": chunk, "s_range": sr, "cost_mode": "mainnet", "entry_mode": "taker"}))
    enc_pl = []
    for tag, task in pl_tasks:
        enc = dict(task)
        enc["variants"] = [(f"{tag}::{pid_}", v) for pid_, v in task["variants"]]
        enc_pl.append(enc)
    pl_results = {"oos": {}, "train": {}}
    for out_list in pool.imap_unordered(QC.worker_eval_batch, enc_pl, chunksize=2):
        for row in out_list:
            tag, pid_s = row["vid"].split("::", 1)
            s = row["summary"]
            pl_results[tag][int(pid_s)] = {"pnl": s["pnl"], "t": s["t_stat"], "n": s["n"], "max_dd": s["max_dd"]}
    save_json("stageD_placebos.json", pl_results)

    # Parameter plateau robustness for Track A finalists on TRAIN+VAL (perturb stop bps/mult ±20%, tp_rr ±0.5)
    plateau = {}
    for m in pre_reg["trackA_finalists"]:
        vid = m["vid"]
        sp0, v0 = m["spec"], m["variant"]
        neighbors = []
        for sfac in (0.8, 1.2):
            st = dict(sp0["stop"])
            if st["mode"] == "fixed":
                st["bps"] = st["bps"] * sfac
            elif st["mode"] in ("atr", "sigma"):
                st["mult"] = st.get("mult", 2.0) * sfac
            for tpdelta in (-0.5, 0.5):
                if v0.get("exit_flip"):
                    vv = dict(v0)
                else:
                    vv = dict(v0, tp_rr=max(0.8, v0.get("tp_rr", 2.0) + tpdelta))
                neighbors.append((f"{sfac}_{tpdelta}", dict(sp0, stop=st), vv))
        nb_tasks = []
        for nk, nsp, nvv in neighbors:
            nb_tasks.append((nk, {"spec": nsp, "variants": [(nk, nvv)], "s_range": tv_range, "cost_mode": "mainnet", "entry_mode": "taker"}))
        enc_nb = [{"spec": t["spec"], "variants": [(f"nb::{nk}", v) for nk, v in t["variants"]], "s_range": t["s_range"], "cost_mode": "mainnet", "entry_mode": "taker"} for nk, t in nb_tasks]
        # run inline (small)
        res_nb = []
        for e in enc_nb:
            out = QC.worker_eval_batch(e)
            res_nb.append(out[0]["summary"]["pnl"])
        plateau[vid] = {
            "neighbor_pnls_tv": [round(x, 3) for x in res_nb],
            "median_neighbor_pnl_tv": round(statistics.median(res_nb), 3),
            "frac_neighbors_positive_tv": round(sum(1 for x in res_nb if x > 0) / len(res_nb), 3),
        }

    # Assemble OOS report for all candidates
    report_rows = []
    for m in all_cands:
        vid = m["vid"]
        base_item = oos_full.get(vid, {})
        summ_oos = base_item.get("summary") or {}
        trades_oos = base_item.get("trades") or []
        tv_item = tv_full.get(vid, {})
        tv_daily = None
        if tv_item:
            meta_tv = tv_item.get("meta")
            # reconstruct daily pnls from trades close time
            day_map = {}
            for t in tv_item.get("trades", []):
                dk = datetime.fromtimestamp(t["close_t"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
                day_map[dk] = day_map.get(dk, 0.0) + t["pnl"]
            # fill zero days across span for honest SR denominator
            all_days = sorted(day_map.keys())
            tv_daily_vals = [day_map[d] for d in all_days] if all_days else []
        oos_day_map = {}
        for t in trades_oos:
            dk = datetime.fromtimestamp(t["close_t"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            oos_day_map[dk] = oos_day_map.get(dk, 0.0) + t["pnl"]
        if oos_day_map:
            from datetime import timedelta as _td
            d_cur = datetime.fromtimestamp(QC.G["TL"][oos_range[0]] / 1000, tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            d_end = datetime.fromtimestamp(QC.G["TL"][oos_range[1] - 1] / 1000, tz=timezone.utc)
            oos_cal = []
            while d_cur <= d_end:
                oos_cal.append(oos_day_map.get(d_cur.strftime("%Y-%m-%d"), 0.0))
                d_cur += _td(days=1)
        else:
            oos_cal = []
        dsr_oos = deflated_sharpe(oos_cal, trial_sr_var, n_trials) if oos_cal else {"dsr": None}

        pl_oos_pnls = [v["pnl"] for v in pl_results["oos"].values() if v["n"] >= 30]
        pct_vs_placebo = (sum(1 for x in pl_oos_pnls if summ_oos.get("pnl", -1e9) > x) / len(pl_oos_pnls) * 100) if pl_oos_pnls and summ_oos.get("n") else None

        report_rows.append({
            "vid": vid, "label": m["label"], "spec": m["spec"], "variant": m["variant"],
            "train": m.get("train"), "val": m.get("val"), "train_val_summary": m.get("train_val"),
            "oos": summ_oos, "oos_stress": rob_summ.get(vid, {}).get("stress"),
            "oos_maker0": rob_summ.get(vid, {}).get("maker0"), "oos_maker2": rob_summ.get(vid, {}).get("maker2"),
            "mc_oos": mc_map.get(vid), "dsr_oos": dsr_oos,
            "percentile_vs_oos_placebos": round(pct_vs_placebo, 2) if pct_vs_placebo is not None else None,
            "plateau": plateau.get(vid),
            "oos_by_coin": summ_oos.get("by_coin"), "oos_by_reason": summ_oos.get("by_reason"),
        })
    save_json("stageD_oos_report.json", report_rows)
    # Save trades for audit
    tr_save = {str(vid): item.get("trades", []) for vid, item in oos_full.items()}
    with gzip.open(QC.REPORT_DIR / "stageD_oos_trades.json.gz", "wt") as f:
        json.dump(tr_save, f)

    # Summary printout
    pl_oos_pnls = [v["pnl"] for v in pl_results["oos"].values() if v["n"] >= 30]
    pl_tr_pnls = [v["pnl"] for v in pl_results["train"].values() if v["n"] >= 30]
    print(f"\nPlacebo (random entries, {len(pl_oos_pnls)} matched configs):")
    if pl_oos_pnls:
        sp_sorted = sorted(pl_oos_pnls)
        print(f"  OOS random pnl: median ${statistics.median(pl_oos_pnls):.2f}, p90 ${sp_sorted[int(len(sp_sorted)*0.9)]:.2f}, p95 ${sp_sorted[int(len(sp_sorted)*0.95)]:.2f}, max ${max(pl_oos_pnls):.2f}, frac>0 = {sum(1 for x in pl_oos_pnls if x>0)/len(pl_oos_pnls)*100:.1f}%")
        print(f"  TRAIN random max pnl ${max(pl_tr_pnls):.2f} (best-of-{len(pl_tr_pnls)} in-sample luck benchmark)")

    for r in report_rows:
        o = r["oos"] or {}
        st = r.get("oos_stress") or {}
        print(f"OOS {str(r['vid']):>4s} pnl=${o.get('pnl',0):7.2f} n={o.get('n',0):3d} pf={o.get('pf')} t={o.get('t_stat')} dd=${o.get('max_dd',0):.1f} | stress=${st.get('pnl',0):.2f} | pctl_vs_luck={r['percentile_vs_placebos']} | {r['label'][:80]}", flush=True)
    print(f"Stage D done in {time.time()-t0:.1f}s", flush=True)
    return report_rows


def _keep_trades_worker(task):
    keep = task.get("keep_trades", False)
    out = []
    for vid, v in task["variants"]:
        s0, s1 = task["s_range"]
        summ, tr, meta = QC.run_single_config(task["spec"], v, s0, s1,
                                              cost_mode=task.get("cost_mode", "mainnet"),
                                              entry_mode=task.get("entry_mode", "taker"),
                                              maker_offset_bps=task.get("maker_offset_bps", 1.0), keep_trades=True)
        d = {"vid": vid, "summary": summ}
        if keep:
            d["trades"] = tr
        out.append(d)
    return out


def _mc_worker(args):
    vid, trades = args
    return (vid, {
        "iid": monte_carlo_bootstrap(trades, n_sims=5000, seed=12345, block=1),
        "block5": monte_carlo_bootstrap(trades, n_sims=5000, seed=12345, block=5),
    })


def stage_e(pool):
    print("\n=== STAGE E: Rolling walk-forward (30d train -> 10d OOS) + weekly stability ===", flush=True)
    t0 = time.time()
    tl = QC.G["TL"]
    # Build walk-forward candidate pool: deterministic stratified sample of Stage B grid
    b_rows = load_gz("stageB_train.json.gz")
    # deduplicate by (spec, variant) and take stratified subset across (kind, tf_ms)
    pool_map = {}
    fam_counts = Counter()
    for r in sorted(b_rows, key=lambda r: r["vid"]):
        fk = (r["spec"]["kind"], r["spec"]["tf_ms"])
        # deterministic stride across full grid
        if r["vid"] % 9 != 0:
            continue
        pool_map[r["vid"]] = (r["spec"], r["variant"], r["label"])
    wf_items = sorted(pool_map.items())
    print(f"Walk-forward candidate pool: {len(wf_items)} configs per fold", flush=True)

    # Folds: 30d train -> 10d OOS starting Oct 1, 2026 through Dec 25, 2026
    import bisect
    from datetime import timedelta
    fold_defs = []
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    end = datetime.fromtimestamp(tl[-1] / 1000, tz=timezone.utc)
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=10), end)
        tr_s = bisect.bisect_left(tl, int((cur - timedelta(days=30)).timestamp() * 1000))
        tr_e = bisect.bisect_left(tl, int(cur.timestamp() * 1000))
        oo_s = tr_e
        oo_e = bisect.bisect_left(tl, int(nxt.timestamp() * 1000))
        if oo_e > oo_s + 60:
            fold_defs.append((cur.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d"), tr_s, tr_e, oo_s, oo_e))
        cur = nxt

    grouped = {}
    for vid, (sp, v, _) in wf_items:
        skey = json.dumps({"s": sp, "v": v}, sort_keys=True)
        grouped.setdefault(skey, (sp, []))[1].append((vid, v))

    fold_results = []
    for fi, (d0, d1, tr_s, tr_e, oo_s, oo_e) in enumerate(fold_defs):
        ft0 = time.time()
        tasks_tr = []
        for skey, (sp, vlist) in grouped.items():
            for i in range(0, len(vlist), 30):
                tasks_tr.append({"spec": sp, "variants": vlist[i:i + 30], "s_range": (tr_s, tr_e), "cost_mode": "mainnet", "entry_mode": "taker"})
        tr_res = {}
        for out_list in pool.imap_unordered(QC.worker_eval_batch, tasks_tr, chunksize=2):
            for row in out_list:
                tr_res[row["vid"]] = row["summary"]
        elig = [(vid, s) for vid, s in tr_res.items() if s["n"] >= 30 and s["pnl"] > 0 and not s["halted_dd"]]
        elig.sort(key=lambda x: (x[1]["t_stat"], x[1]["pnl"]), reverse=True)
        top3 = elig[:3]
        oos_runs = []
        for vid, s_tr in top3:
            sp, v, lbl = pool_map[vid]
            s_oos, tr_oos, meta_oos = QC.run_single_config(sp, v, oo_s, oo_e, cost_mode="mainnet", keep_trades=True)
            oos_runs.append({"vid": vid, "label": lbl, "train_pnl": s_tr["pnl"], "train_t": s_tr["t_stat"], "train_n": s_tr["n"],
                             "oos_pnl": s_oos["pnl"], "oos_n": s_oos["n"], "oos_pf": s_oos["pf"]})
        # Baseline over identical fold window
        bspec, bvar = QC.make_baseline_spec_variant()
        s_base, _, _ = QC.run_single_config(bspec, bvar, oo_s, oo_e, cost_mode="mainnet", keep_trades=True)
        fold_results.append({
            "fold": fi + 1, "oos_period": [d0, d1], "n_eligible_in_fold": len(elig),
            "top1_oos": oos_runs[0] if oos_runs else None, "top3_mean_oos_pnl": round(statistics.mean([r["oos_pnl"] for r in oos_runs]), 4) if oos_runs else None,
            "top3_runs": oos_runs, "baseline_oos_pnl": s_base["pnl"], "baseline_oos_n": s_base["n"],
            "elapsed_s": round(time.time() - ft0, 1),
        })
        print(f"Fold {fi+1} {d0}->{d1}: best={oos_runs[0]['label'][:55] if oos_runs else None} top1 OOS=${oos_runs[0]['oos_pnl'] if oos_runs else None} top3avg=${fold_results[-1]['top3_mean_oos_pnl']} baseline=${s_base['pnl']} ({time.time()-ft0:.0f}s)", flush=True)
    save_json("stageE_walkforward.json", fold_results)

    # Weekly stability table for live baseline + selected fixed strategies (top from stage D report by OOS pnl — descriptive only)
    d_path = QC.REPORT_DIR / "stageD_oos_report.json"
    stability = {}
    fixed_watch = [(-1, None, None)]
    if d_path.exists():
        d_rows = json.loads(d_path.read_text())
        track_a_ids = {m["vid"] for m in json.loads((QC.REPORT_DIR / "shortlist_preregistered.json").read_text())["trackA_finalists"]}
        ranked_d = sorted([r for r in d_rows if r["vid"] in track_a_ids], key=lambda r: r["oos"]["pnl"] if r["oos"] else -1e9, reverse=True)
        for r in ranked_d[:3]:
            fixed_watch.append((r["vid"], r["spec"], r["variant"]))
    bspec, bvar = QC.make_baseline_spec_variant()
    full_s, full_e = QC.G["SLICES"]["full_test"]
    # Monday boundaries from Sep 1 to Dec 25
    weeks = []
    wcur = datetime(2026, 8, 31, tzinfo=timezone.utc)  # Monday
    while wcur < datetime(2026, 12, 25, tzinfo=timezone.utc):
        wnxt = wcur + timedelta(days=7)
        w0 = bisect.bisect_left(tl, int(wcur.timestamp() * 1000))
        w1 = bisect.bisect_left(tl, min(int(wnxt.timestamp() * 1000), tl[-1]))
        weeks.append((wcur.strftime("%m-%d"), w0, w1))
        wcur = wnxt
    for vid, sp, v in fixed_watch:
        sp_use, v_use = (bspec, bvar) if vid == -1 else (sp, v)
        _, tr_all, _ = QC.run_single_config(sp_use, v_use, full_s, full_e, keep_trades=True)
        wk_pnl = []
        for wl, w0, w1 in weeks:
            t_end_ms = tl[min(w1, len(tl) - 1)]
            pnl_w = sum(t["pnl"] for t in tr_all if t["open_t"] >= tl[w0] and t["close_t"] <= t_end_ms)
            wk_pnl.append(round(pnl_w, 2))
        pos_weeks = sum(1 for x in wk_pnl if x > 0)
        stability[str(vid)] = {"label": "LIVE_BASELINE" if vid == -1 else next(r["label"] for r in d_rows if r["vid"] == vid),
                              "weeks": [w[0] for w in weeks], "weekly_pnl": wk_pnl, "positive_weeks": pos_weeks, "n_weeks": len(wk_pnl)}
    save_json("stageE_weekly_stability.json", stability)
    print(f"Stage E done in {time.time()-t0:.1f}s", flush=True)
    return fold_results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phases", default="A,B,C")
    ap.add_argument("--procs", type=int, default=10)
    args = ap.parse_args()
    phases = [p.strip().upper() for p in args.phases.split(",") if p.strip()]
    t0 = time.time()
    print("Initializing shared datasets & timeframe maps...", flush=True)
    QC.init_shared()
    tl = QC.G["TL"]
    print(f"Common 1m bars: {len(tl)} from {iso(tl[0])} to {iso(tl[-1])} UTC", flush=True)
    for k, (s0, s1) in QC.G["SLICES"].items():
        print(f"  slice {k}: {iso(tl[s0])} -> {iso(tl[min(s1, len(tl)-1)])} ({s1-s0} bars)", flush=True)
    save_json("run_manifest_slices.json", {k: [iso(tl[s0]), iso(tl[min(s1, len(tl) - 1)])] for k, (s0, s1) in QC.G["SLICES"].items()})

    ctx = mp.get_context("fork")
    with ctx.Pool(processes=args.procs) as pool:
        if "A" in phases:
            stage_a(pool)
        if "B" in phases:
            stage_b(pool)
        if "C" in phases:
            stage_c(pool)
        if "D" in phases:
            stage_d(pool)
        if "E" in phases:
            stage_e(pool)
    print(f"\nAll requested phases ({phases}) completed in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
