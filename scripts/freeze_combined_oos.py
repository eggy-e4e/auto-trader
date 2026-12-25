"""Freeze combined pre-registered OOS candidate list BEFORE any OOS run; SHA256 lock verified by run_oos_final.py."""
import hashlib
import json
from datetime import datetime, timezone

import hl_quant_common as QC
import hl_wave2 as W2


def main():
    QC.init_shared()
    w1_path = QC.REPORT_DIR / "shortlist_preregistered.json"
    w1_sha = json.loads((QC.REPORT_DIR / "shortlist_sha256.json").read_text())["sha256"]
    assert hashlib.sha256(w1_path.read_bytes()).hexdigest() == w1_sha, "Wave 1 shortlist hash mismatch"
    w1 = json.loads(w1_path.read_text())
    w2_path = QC.REPORT_DIR / "wave2_shortlist.json"
    assert w2_path.exists(), "wave2_shortlist.json missing — run Wave 2 before freezing combined OOS"
    w2 = json.loads(w2_path.read_text())

    bspec, bvar = QC.make_baseline_spec_variant()
    cands = []

    def add(cid, track, label, mode, spec=None, kind=None, tf_ms=None, params=None, stop=None, variant=None,
            exec_mode=None, train=None, val=None, train_val=None, maker_offset_bps=1.0):
        if exec_mode is not None:
            em = W2.EXEC_MODES[exec_mode]
            entry_mode, mo, mtp = em["entry_mode"], em["maker_offset_bps"], em["maker_tp"]
        else:
            entry_mode = "taker"
            mo = maker_offset_bps
            mtp = False
        cands.append({
            "cid": cid, "track": track, "label": label, "mode": mode,
            "spec": spec, "kind": kind, "tf_ms": tf_ms, "params": params, "stop": stop, "variant": variant,
            "exec_mode": exec_mode or f"custom({entry_mode},{mo},mt={mtp})",
            "primary_entry_mode": entry_mode, "primary_maker_offset_bps": mo, "primary_maker_tp": mtp,
            "train": train, "val": val, "train_val": train_val,
        })

    add("BASE", "Baseline", "LIVE baseline EMA(12,48)@1m st30.5-150 sg2 tp2 T/T", "w1", spec=bspec, variant=bvar, exec_mode="T/T",
        train=None, val=None, train_val=None)

    for i, m in enumerate(w1["trackA_finalists"]):
        add(f"W1A_{i}", "W1_TrackA", m["label"], "w1", spec=m["spec"], variant=m["variant"], exec_mode="T/T",
            train=m["train"], val=m["val"], train_val=m["train_val"])
    for i, m in enumerate(w1["trackB_diagnostic"]):
        add(f"W1B_{i}", "W1_TrackB_diag", m["label"], "w1", spec=m["spec"], variant=m["variant"], exec_mode="T/T",
            train=m["train"], val=m["val"], train_val=m["train_val"])
    for i, m in enumerate(w1["trackM_maker_finalists"]):
        add(f"W1M_{i}", "W1_TrackM_maker", m["label"], "w1", spec=m["spec"], variant=m["variant"], exec_mode="M/T",
            train=m["train"], val=m["val"], train_val=m["train_val"])
    for i, m in enumerate(w2["finalists"]):
        add(f"W2_{i}", "W2_TrackA2", m["label"], "w2", kind=m["kind"], tf_ms=m["tf_ms"], params=m["params"], stop=m["stop"],
            variant=m["variant"], exec_mode=m["exec_mode"],
            train={k: m["train"][k] for k in ("n", "pnl", "fees", "pf", "wr", "t", "dd", "halted") if k in m["train"]},
            val={k: m["val"][k] for k in ("n", "pnl", "fees", "pf", "win_rate", "t_stat", "max_dd", "halted_dd")},
            train_val={k: m["train_val"][k] for k in ("n", "pnl", "fees", "pf", "win_rate", "t_stat", "max_dd", "halted_dd")})

    obj = {
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "wave1_shortlist_sha256": w1_sha,
        "wave2_n_eligible": w2["n_eligible"],
        "selection_notes": (
            "OOS window (2026-11-25 to 2026-12-25) has NOT been evaluated for any candidate in this file at freeze time. "
            "Primary OOS execution = pre-selected on TRAIN/VAL only (Track A/B T/T taker, Track M maker 1bp entry + taker TP, Wave 2 its TRAIN-chosen exec_mode, Baseline T/T). "
            "Secondary execution matrix (T/T mainnet, T/T stress, T/MT, M/T, M/MT, M0/MT) is reported for ALL candidates equally as robustness context."
        ),
        "n_candidates": len(cands),
        "candidates": cands,
    }
    out = QC.REPORT_DIR / "combined_oos_preregistered.json"
    out.write_text(json.dumps(obj, indent=2))
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    (QC.REPORT_DIR / "combined_oos_sha256.json").write_text(json.dumps({"sha256": sha, "frozen_at_utc": obj["frozen_at_utc"]}, indent=2))
    print(f"Froze {len(cands)} OOS candidates (W1A={len(w1['trackA_finalists'])}, W1B={len(w1['trackB_diagnostic'])}, W1M={len(w1['trackM_maker_finalists'])}, W2={len(w2['finalists'])}) sha256={sha[:16]}")
    from collections import Counter
    print("Track counts:", Counter(c["track"] for c in cands))
    print("Exec modes:", Counter((c["primary_entry_mode"], c["primary_maker_tp"]) for c in cands))


if __name__ == "__main__":
    main()
