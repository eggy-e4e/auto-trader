"""Wave 1 Stage C (TRAIN-only selection -> VAL validation) + Track M maker-entry track; freezes & hashes shortlist before OOS."""
import gzip
import hashlib
import json
import multiprocessing as mp
import time
from collections import Counter
from datetime import datetime, timezone

import hl_quant_common as QC
import run_hl_quant as RQ


def run_pool_by_exec_clean(pool, items):
    grouped = {}
    for vid, sp, v, em, mo in items:
        skey = (json.dumps(sp, sort_keys=True), em, mo)
        grouped.setdefault(skey, (sp, em, mo, []))[3].append((vid, v))
    S = QC.G["SLICES"]
    enc_tasks = []
    for skey, (sp, em, mo, vlist) in grouped.items():
        for tag, sname in (("val", "val"), ("train_val", "train_val")):
            for i in range(0, len(vlist), 30):
                chunk = vlist[i:i + 30]
                tag2 = f"{tag}|{em}|{mo}"
                enc_tasks.append({
                    "spec": sp, "variants": [(f"{tag2}::{vid}", v) for vid, v in chunk],
                    "s_range": S[sname], "cost_mode": "mainnet", "entry_mode": em, "maker_offset_bps": mo,
                })
    raw = {}
    for out_list in pool.imap_unordered(QC.worker_eval_batch, enc_tasks, chunksize=1):
        for row in out_list:
            left, vid_s = row["vid"].rsplit("::", 1)
            tag, em, mo_s = left.split("|")
            vid = int(vid_s)
            summ = row["summary"]
            comp = RQ.compact_row({"vid": vid, "label": "", "spec": row["spec"], "variant": row["variant"], "summary": summ})
            raw.setdefault((vid, em), {})[tag] = comp
    merged = {}
    for vid, sp, v, em, mo in items:
        rec = raw.get((vid, em), {})
        if "val" in rec and "train_val" in rec:
            merged[(vid, em)] = (rec["val"], rec["train_val"])
    return merged


def main():
    t0 = time.time()
    QC.init_shared()
    S = QC.G["SLICES"]
    ctx = mp.get_context("fork")
    with ctx.Pool(10) as pool:
        rows_t = RQ.load_gz("stageB_train.json.gz")
        rows_m = RQ.load_gz("stageB_maker_train.json.gz")

        # Taker VAL pool (TRAIN-only selection)
        elig40 = [r for r in rows_t if r["n"] >= 40 and r["pnl"] > 0 and not r["halted"]]
        top_t = sorted(elig40, key=lambda r: r["t"], reverse=True)[:600]
        top_pf = sorted([r for r in rows_t if r["n"] >= 50 and r["pnl"] > 0 and not r["halted"]], key=lambda r: r["pf"], reverse=True)[:250]
        fam_picked = []
        counts = Counter()
        for r in sorted(rows_t, key=lambda r: r["t"], reverse=True):
            if r["n"] >= 25 and r["pnl"] > 0 and not r["halted"]:
                fk = (r["spec"]["kind"], r["spec"]["tf_ms"])
                if counts[fk] < 5:
                    fam_picked.append(r)
                    counts[fk] += 1
        val_pool_map = {}
        for r in top_t + top_pf + fam_picked:
            val_pool_map[r["vid"]] = (r["spec"], r["variant"], "taker", 1.0)
        items_t = [(vid, sp, v, em, mo) for vid, (sp, v, em, mo) in sorted(val_pool_map.items())]
        print(f"VAL pool: taker={len(items_t)}", flush=True)

        # Maker VAL pool (TRAIN-only selection from maker-entry TRAIN runs)
        m_elig = [r for r in rows_m if r["n"] >= 30 and r["pnl"] > 0 and not r["halted"]]
        m_top_t = sorted(m_elig, key=lambda r: r["t"], reverse=True)[:300]
        m_fam = []
        m_counts = Counter()
        for r in sorted(rows_m, key=lambda r: r["t"], reverse=True):
            if r["n"] >= 20 and r["pnl"] > 0 and not r["halted"]:
                fk = (r["spec"]["kind"], r["spec"]["tf_ms"])
                if m_counts[fk] < 3:
                    m_fam.append(r)
                    m_counts[fk] += 1
        m_pool_map = {}
        for r in m_top_t + m_fam:
            m_pool_map[r["vid"]] = (r["spec"], r["variant"], "maker", 1.0)
        items_m = [(vid, sp, v, em, mo) for vid, (sp, v, em, mo) in sorted(m_pool_map.items())]
        print(f"VAL pool: maker={len(items_m)}", flush=True)

        taker_res = run_pool_by_exec_clean(pool, items_t)
        print(f"Taker VAL runs done in {time.time()-t0:.0f}s", flush=True)
        maker_res = run_pool_by_exec_clean(pool, items_m)
        print(f"Maker VAL runs done in {time.time()-t0:.0f}s", flush=True)

    train_map_t = {r["vid"]: r for r in rows_t if r["vid"] in {vid for vid, *_ in items_t}}
    train_map_m = {r["vid"]: r for r in rows_m if r["vid"] in {vid for vid, *_ in items_m}}

    def build_merged(pool_items, tmap, res, em_label):
        out = []
        for vid, sp, v, em, mo in pool_items:
            if (vid, em) not in res:
                continue
            va, tv = res[(vid, em)]
            tr = dict(tmap[vid])
            tr["entry_mode"] = em
            va["entry_mode"] = em
            tv["entry_mode"] = em
            out.append({
                "vid": vid, "entry_mode": em, "maker_offset_bps": mo, "spec": sp, "variant": v,
                "label": QC.spec_label(sp["kind"], sp["tf_ms"] // 60_000, sp["params"]) + " :: " + QC.variant_label(v) + f" [{em_label}]",
                "train": tr, "val": va, "train_val": tv,
            })
        return out

    merged_t = build_merged(items_t, train_map_t, taker_res, "T/T")
    merged_m = build_merged(items_m, train_map_m, maker_res, "M/T")
    RQ.save_json("stageC_merged_val.json", merged_t)
    RQ.save_json("stageC_merged_val_maker.json", merged_m)

    elig = [m for m in merged_t if m["train"]["n"] >= 40 and m["val"]["n"] >= 25 and m["train"]["pnl"] > 0 and m["val"]["pnl"] > 0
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
    b_sorted = sorted([m for m in merged_t if m["train"]["n"] >= 40 and not m["train"]["halted"] and m["train"]["pnl"] > 0],
                      key=lambda m: m["train"]["t"], reverse=True)
    fset = {m["vid"] for m in finalists}
    for m in b_sorted:
        if m["vid"] not in fset:
            track_b.append(m)
        if len(track_b) >= 10:
            break

    elig_m = [m for m in merged_m if m["train"]["n"] >= 30 and m["val"]["n"] >= 20 and m["train"]["pnl"] > 0 and m["val"]["pnl"] > 0
              and not m["train_val"]["halted"] and m["train_val"]["dd"] <= 24.0]
    elig_m.sort(key=lambda m: (min(m["train"]["t"], m["val"]["t"]), m["train_val"]["t"]), reverse=True)
    track_m = []
    mfc = Counter()
    for m in elig_m:
        fk = (m["spec"]["kind"], m["spec"]["tf_ms"])
        if mfc[fk] < 3:
            track_m.append(m)
            mfc[fk] += 1
        if len(track_m) >= 12:
            break

    pre_reg = {
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "selection_rule": (
            "Track A: pnl_train>0 & pnl_val>0, n_train>=40, n_val>=25, unhalted TRAIN+VAL, max_dd_tv<=$24, rank by min(t_train,t_val), max 4 per (kind,tf_ms), top 25. "
            "Track B diagnostic: top 10 TRAIN t-stat (unhalted, n_train>=40, pnl_train>0) not in Track A. "
            "Track M (maker entry 1bp offset): pnl_train>0 & pnl_val>0, n_train>=30, n_val>=20, unhalted TRAIN+VAL, max_dd_tv<=$24, rank by min(t_train,t_val), max 3 per family, top 12; executed with maker entry in OOS."
        ),
        "oos_range_utc": [RQ.iso(QC.G["TL"][S["oos"][0]]), RQ.iso(QC.G["TL"][S["oos"][1] - 1])],
        "n_eligible_trackA": len(elig),
        "n_eligible_trackM": len(elig_m),
        "trackA_finalists": finalists,
        "trackB_diagnostic": track_b,
        "trackM_maker_finalists": track_m,
    }
    p = RQ.save_json("shortlist_preregistered.json", pre_reg)
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    RQ.save_json("shortlist_sha256.json", {"sha256": digest})
    print(f"Track A eligible={len(elig)} -> {len(finalists)} finalists | Track M eligible={len(elig_m)} -> {len(track_m)} finalists | hash={digest[:16]}", flush=True)
    for name, lst in (("TrackA", finalists[:10]), ("TrackM", track_m[:8])):
        for m in lst:
            print(f"  {name} {m['label'][:100]} | tr ${m['train']['pnl']:.2f} (t={m['train']['t']:.2f},n={m['train']['n']}) | val ${m['val']['pnl']:.2f} (t={m['val']['t']:.2f},n={m['val']['n']})", flush=True)


if __name__ == "__main__":
    main()
