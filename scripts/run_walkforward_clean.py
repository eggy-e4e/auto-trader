"""Leakage-free rolling walk-forward: fixed a-priori grid (not Stage B results), 30d train -> 10d unseen test, 8 folds Oct 5 - Dec 24."""
import json
import multiprocessing as mp
import time
from datetime import datetime, timezone

import hl_quant_common as QC


def fixed_grid():
    out = []
    for tf_ms in (QC.TF_MS["15m"], QC.TF_MS["1h"]):
        for fast, slow in ((8, 32), (12, 48), (20, 80)):
            for tr in (None, "4h200"):
                p = {"fast": fast, "slow": slow}
                if tr:
                    p["trend_span"] = tr
                for st in ({"mode": "fixed", "bps": 100}, {"mode": "fixed", "bps": 200}, {"mode": "atr", "mult": 2.0}):
                    for ex in ({"tp_rr": 1.5}, {"tp_rr": 2.5}, {"tp_rr": 99.0, "exit_flip": True}):
                        for direction, watch in (("both", "ALL6"), ("long", "ALL6"), ("short", "ALL6")):
                            vv = dict(ex, direction=direction, watch=watch, cooldown_min=10.0)
                            out.append(({"kind": "ema_cross", "tf_ms": tf_ms, "params": p, "stop": st}, vv))
        for lb in (20, 40):
            p = {"lookback": lb}
            for st in ({"mode": "fixed", "bps": 100}, {"mode": "fixed", "bps": 200}, {"mode": "atr", "mult": 2.0}):
                for ex in ({"tp_rr": 1.5}, {"tp_rr": 2.5}, {"tp_rr": 99.0, "exit_flip": True}):
                    for direction in ("both", "long"):
                        vv = dict(ex, direction=direction, watch="ALL6", cooldown_min=10.0, clusters="none")
                        out.append(({"kind": "donchian", "tf_ms": tf_ms, "params": p, "stop": st}, vv))
        for per, lo, hi in ((7, 25, 75), (7, 20, 80)):
            p = {"rsi_period": per, "rsi_low": lo, "rsi_high": hi}
            for st in ({"mode": "fixed", "bps": 80}, {"mode": "atr", "mult": 2.0}):
                for ex in ({"tp_rr": 1.0}, {"tp_rr": 1.5}):
                    vv = dict(ex, direction="both", watch="ALL6", cooldown_min=10.0)
                    out.append(({"kind": "rsi_mr", "tf_ms": tf_ms, "params": p, "stop": st}, vv))
    for zin in (2.0, 2.5):
        p = {"z_period": 20, "z_entry": zin}
        for st in ({"mode": "fixed", "bps": 100},):
            for ex in ({"tp_rr": 1.0}, {"tp_rr": 1.5}):
                vv = dict(ex, direction="both", watch="ALL6", cooldown_min=10.0)
                out.append(({"kind": "bollinger_mr", "tf_ms": QC.TF_MS["15m"], "params": p, "stop": st}, vv))
    for sp, v in out:
        v["stop"] = sp["stop"]
    return out


def batch_worker(task):
    s_range, items = task
    out = []
    for i, sp, v in items:
        s = QC.run_single_config(sp, v, s_range[0], s_range[1], cost_mode="mainnet", entry_mode="taker")
        out.append((i, s["n"], s["pnl"], s["t_stat"], s["max_dd"], s["halted_dd"], s["pf"]))
    return out


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def main():
    t0 = time.time()
    QC.init_shared()
    tl = QC.G["TL"]
    grid = fixed_grid()
    import bisect
    folds = []
    day_ms = 86_400_000
    for k in range(8):
        test_start_ms = QC.utc_ms(2026, 10, 5) + k * 10 * day_ms
        test_end_ms = test_start_ms + 10 * day_ms
        train_start_ms = test_start_ms - 30 * day_ms
        folds.append({
            "fold": k,
            "train_ms": (train_start_ms, test_start_ms),
            "test_ms": (test_start_ms, test_end_ms),
            "s_train": (bisect.bisect_left(tl, train_start_ms), bisect.bisect_left(tl, test_start_ms)),
            "s_test": (bisect.bisect_left(tl, test_start_ms), bisect.bisect_left(tl, test_end_ms)),
        })

    ctx = mp.get_context("fork")
    fold_summaries = []
    wf_top1_total, wf_cash_total, wf_top3avg_total, base_total = 0.0, 0.0, 0.0, 0.0
    with ctx.Pool(10) as pool:
        for f in folds:
            batches = []
            for i in range(0, len(grid), 40):
                batches.append((f["s_train"], [(j, grid[j][0], grid[j][1]) for j in range(i, min(i + 40, len(grid)))]))
            res = []
            for br in pool.imap_unordered(batch_worker, batches, chunksize=1):
                res.extend(br)
            # Rank by t_stat among pnl>0 & !halted & n>=25
            pos = [r for r in res if r[2] > 0 and not r[5] and r[1] >= 25]
            pos.sort(key=lambda r: r[3], reverse=True)
            top3_idx = [r[0] for r in pos[:3]]
            bspec, bvar = QC.make_baseline_spec_variant()
            base_s = QC.run_single_config(bspec, bvar, f["s_test"][0], f["s_test"][1])
            fold_rec = {
                "fold": f["fold"],
                "train_utc": [iso(f["train_ms"][0]), iso(f["train_ms"][1])],
                "test_utc": [iso(f["test_ms"][0]), iso(f["test_ms"][1])],
                "n_train_candidates": len(res), "n_train_positive_unhalted": len(pos),
                "baseline_test_pnl": base_s["pnl"],
            }
            # Always-trade top1 (even if negative TRAIN pnl pick max t)
            all_sorted = sorted(res, key=lambda r: r[3], reverse=True)
            naive_top_idx = all_sorted[0][0]
            sp_n, v_n = grid[naive_top_idx]
            naive_s = QC.run_single_config(sp_n, v_n, f["s_test"][0], f["s_test"][1])
            fold_rec["naive_top1_test_pnl"] = naive_s["pnl"]
            if top3_idx:
                t1_sp, t1_v = grid[top3_idx[0]]
                t1_s = QC.run_single_config(t1_sp, t1_v, f["s_test"][0], f["s_test"][1])
                fold_rec["cash_top1_train_t"] = all_sorted and next(r[3] for r in pos if r[0] == top3_idx[0])
                fold_rec["cash_top1_test_pnl"] = t1_s["pnl"]
                fold_rec["cash_top1_test_n"] = t1_s["n"]
                fold_rec["cash_top1_label"] = QC.spec_label(t1_sp["kind"], t1_sp["tf_ms"] // 60_000, t1_sp["params"]) + " :: " + QC.variant_label(t1_v)
                t3_s = []
                for idx in top3_idx:
                    spx, vx = grid[idx]
                    t3_s.append(QC.run_single_config(spx, vx, f["s_test"][0], f["s_test"][1])["pnl"])
                fold_rec["top3_avg_test_pnl"] = round(sum(t3_s) / len(t3_s), 4)
                wf_cash_total += t1_s["pnl"]
                wf_top3avg_total += fold_rec["top3_avg_test_pnl"]
            else:
                fold_rec["cash_top1_test_pnl"] = 0.0
                fold_rec["top3_avg_test_pnl"] = 0.0
            wf_top1_total += naive_s["pnl"]
            base_total += base_s["pnl"]
            fold_summaries.append(fold_rec)
            print(f"Fold {f['fold']} test {fold_rec['test_utc'][0][:10]}: pos_train={len(pos)}/{len(res)} | naive_top1 ${naive_s['pnl']:.2f} | cash_top1 ${fold_rec['cash_top1_test_pnl']:.2f} | top3avg ${fold_rec['top3_avg_test_pnl']:.2f} | baseline ${base_s['pnl']:.2f}", flush=True)

    out = {
        "grid_size": len(grid), "n_folds": len(folds),
        "cumulative_test_pnl_on_80usd_sleeve": {
            "walkforward_naive_top1_always": round(wf_top1_total, 3),
            "walkforward_cash_filtered_top1": round(wf_cash_total, 3),
            "walkforward_cash_filtered_top3_avg": round(wf_top3avg_total, 3),
            "live_baseline": round(base_total, 3),
        },
        "folds": fold_summaries, "elapsed_sec": round(time.time() - t0, 1),
    }
    (QC.REPORT_DIR / "walkforward_clean.json").write_text(json.dumps(out, indent=2))
    print("Walk-forward totals:", out["cumulative_test_pnl_on_80usd_sleeve"], flush=True)


if __name__ == "__main__":
    main()
