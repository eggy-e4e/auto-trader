"""Resumable, checkpointed Stage B TRAIN sweep with exact run_hl_quant vid numbering."""
import gzip
import json
import multiprocessing as mp
import time

import hl_quant_common as QC
import run_hl_quant as RQ

PART_T = QC.REPORT_DIR / "stageB_train.partial.jsonl"
PART_M = QC.REPORT_DIR / "stageB_maker_train.partial.jsonl"


def build_tasks():
    raw_specs = RQ.build_stage_b_specs()
    meta_rows = []
    vid_counter = 0
    for si, (tf_ms, kind, params, fam) in enumerate(raw_specs):
        spec = {"kind": kind, "tf_ms": tf_ms, "params": params, "stop": {"mode": "fixed", "bps": 50}}
        for v in RQ.variants_for_spec(si, fam, tf_ms):
            v["stop"] = v.pop("stop")
            sp = dict(spec, stop=v["stop"])
            meta_rows.append((vid_counter, sp, v))
            vid_counter += 1
    batch_map = {}
    for vid, sp, v in meta_rows:
        skey = json.dumps({"k": sp["kind"], "t": sp["tf_ms"], "p": sp["params"], "s": sp["stop"]}, sort_keys=True)
        bkey = (skey, v.get("exit_flip", False), v.get("trail", 0.0) > 0)
        batch_map.setdefault(bkey, (sp, []))[1].append((vid, v))

    s_range = QC.G["SLICES"]["train"]
    tasks_taker, tasks_maker = [], []
    for bkey, (sp, vlist) in batch_map.items():
        for i in range(0, len(vlist), 40):
            chunk = vlist[i:i + 40]
            tasks_taker.append({"spec": sp, "variants": chunk, "s_range": s_range, "cost_mode": "mainnet", "entry_mode": "taker"})
            mk_chunk = [cv for cv in chunk if cv[0] % 5 == 0]
            if mk_chunk:
                tasks_maker.append({"spec": sp, "variants": mk_chunk, "s_range": s_range, "cost_mode": "mainnet", "entry_mode": "maker", "maker_offset_bps": 1.0})
    return raw_specs, tasks_taker, tasks_maker


def load_done(path):
    done = {}
    if path.exists():
        with path.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    done[row["vid"]] = row
                except json.JSONDecodeError:
                    continue
    return done


def flush_gz(rows, name):
    with gzip.open(QC.REPORT_DIR / name, "wt") as f:
        for r in sorted(rows, key=lambda x: x["vid"]):
            f.write(json.dumps(r, separators=(",", ":")) + "\n")


def main():
    t0 = time.time()
    QC.init_shared()
    raw_specs, tasks_taker, tasks_maker = build_tasks()

    ctx = mp.get_context("fork")
    with ctx.Pool(10) as pool:
        done_t = load_done(PART_T)
        todo_t = [t for t in tasks_taker if any(vid not in done_t for vid, _ in t["variants"])]
        print(f"Taker tasks: total={len(tasks_taker)} remaining={len(todo_t)} (already {len(done_t)} configs checkpointed)", flush=True)
        with PART_T.open("a") as out_f:
            for i, rows in enumerate(pool.imap_unordered(QC.worker_eval_batch, todo_t, chunksize=1)):
                comp = [RQ.compact_row(r) for r in rows]
                for r in comp:
                    out_f.write(json.dumps(r, separators=(",", ":")) + "\n")
                    done_t[r["vid"]] = r
                out_f.flush()
                if (i + 1) % 100 == 0 or i + 1 == len(todo_t):
                    print(f"  taker {i+1}/{len(todo_t)} tasks ({len(done_t)} total configs) elapsed {time.time()-t0:.0f}s", flush=True)
        all_t = list(done_t.values())
        flush_gz(all_t, "stageB_train.json.gz")

        done_m = load_done(PART_M)
        todo_m = [t for t in tasks_maker if any(vid not in done_m for vid, _ in t["variants"])]
        print(f"Maker tasks: total={len(tasks_maker)} remaining={len(todo_m)}", flush=True)
        with PART_M.open("a") as out_f:
            for i, rows in enumerate(pool.imap_unordered(QC.worker_eval_batch, todo_m, chunksize=1)):
                comp = [RQ.compact_row(r) for r in rows]
                for r in comp:
                    out_f.write(json.dumps(r, separators=(",", ":")) + "\n")
                    done_m[r["vid"]] = r
                out_f.flush()
                if (i + 1) % 100 == 0 or i + 1 == len(todo_m):
                    print(f"  maker {i+1}/{len(todo_m)} tasks ({len(done_m)} total configs) elapsed {time.time()-t0:.0f}s", flush=True)
        all_m = list(done_m.values())
        flush_gz(all_m, "stageB_maker_train.json.gz")

    RQ.save_json("stageB_manifest.json", {
        "n_taker_train": len(all_t), "n_maker_train": len(all_m),
        "n_unique_specs": len(raw_specs), "elapsed_sec": round(time.time() - t0, 1),
        "runner": "run_stage_b_resumable.py",
    })
    pos = [r for r in all_t if r["pnl"] > 0]
    pos40 = [r for r in pos if r["n"] >= 40]
    unh = [r for r in pos40 if not r["halted"]]
    print(f"TRAIN taker: {len(all_t)} configs | pnl>0: {len(pos)} ({len(pos)/max(1,len(all_t))*100:.1f}%) | pnl>0 & n>=40: {len(pos40)} | +unhalted: {len(unh)}", flush=True)
    for r in sorted(all_t, key=lambda x: x["t"], reverse=True)[:12]:
        print(f"  top t={r['t']:.2f} pnl=${r['pnl']:.2f} n={r['n']} pf={r['pf']} dd=${r['dd']:.1f} :: {r['label']}", flush=True)
    print(f"Stage B complete in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
