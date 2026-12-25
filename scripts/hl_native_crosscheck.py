"""Cross-check shortlisted 15m strategies on native HL mainnet & testnet 15m candles (post-OOS verification)."""
import bisect
import json
import pickle
import statistics
import time

import hl_quant_common as QC
from autotrader.backtest_hl import (
    MAINNET_COSTS_BPS,
    TESTNET_COSTS_BPS,
    build_signal,
    default_port_cfg,
    map_htf_to_tf,
    resample_1m_to_tf,
    run_portfolio_backtest,
    summarize_trades,
)


def build_native_exec_and_tf(env, iv, common_t):
    raw = {}
    for c in QC.COINS:
        with (QC.CACHE / f"hl_{env}_{iv}_{c}.pkl").open("rb") as f:
            raw[c] = pickle.load(f)
    t_orig = sorted(set(common_t))
    c_map = {c: {t: i for i, t in enumerate(raw[c]["t"])} for c in QC.COINS}
    exec_cd = {}
    for c in QC.COINS:
        r = raw[c]
        ix = [c_map[c][t] for t in t_orig]
        # execution bar k has open time t_orig[k] and OHLC of native bar whose close is t_orig[k+1]
        exec_cd[c] = {
            "t": [t_orig[k + 1] for k in range(len(t_orig) - 1)],
            "o": [r["o"][ix[k]] for k in range(len(t_orig) - 1)],
            "h": [r["h"][ix[k]] for k in range(len(t_orig) - 1)],
            "l": [r["l"][ix[k]] for k in range(len(t_orig) - 1)],
            "c": [r["c"][ix[k]] for k in range(len(t_orig) - 1)],
            "v": [r["v"][ix[k]] for k in range(len(t_orig) - 1)],
        }
    # signal tf built on full native bars with close_t = t_orig + iv_ms
    iv_ms = QC.TF_MS[iv]
    tf_by_coin = {}
    htf_by_coin = {}
    t_exec = exec_cd["BTC"]["t"]
    maps = {}
    for c in QC.COINS:
        r = raw[c]
        ix = [c_map[c][t] for t in t_orig]
        tf = {
            "t": t_orig, "o": [r["o"][i] for i in ix], "h": [r["h"][i] for i in ix],
            "l": [r["l"][i] for i in ix], "c": [r["c"][i] for i in ix], "v": [r["v"][i] for i in ix],
            "close_t": [t + iv_ms for t in t_orig], "tf_ms": iv_ms,
        }
        tf_by_coin[c] = tf
        # native 1h bars for trend filter
        htf = resample_1m_to_tf(exec_cd[c]["t"], exec_cd[c]["o"], exec_cd[c]["h"], exec_cd[c]["l"], exec_cd[c]["c"], exec_cd[c]["v"], QC.TF_MS["1h"])
        # override htf close_t properly: resample groups t by hour so b[0] is hour open -> close_t correct
        htf_by_coin[c] = htf
        n1 = len(t_exec)
        aj1 = [0] * n1
        sigct = [0] * n1
        ct = tf["close_t"]
        for k, t in enumerate(t_exec):
            j = bisect.bisect_right(ct, t) - 1
            if j >= 0 and t - ct[j] < 60000:
                aj1[k] = j + 1
                sigct[k] = ct[j]
        maps[c] = {"active_j1": aj1, "sigct": sigct, "jc1": [x + 1 for x in htf["idx_at_close_1m"]]}
    return exec_cd, tf_by_coin, htf_by_coin, maps


def run_native_candidate(sp, v, exec_cd, tf_by_coin, htf_by_coin, maps, cost, entry_mode="taker"):
    port = default_port_cfg()
    if v.get("cooldown_min") is not None:
        port["cooldown_minutes"] = float(v["cooldown_min"])
    if v.get("clusters") == "none":
        port["correlation_clusters"] = {}
        port["cluster_max_positions"] = 99
    port["watch_coins"] = list(QC.UNIVERSES.get(v.get("watch", "ALL6"), QC.UNIVERSES["ALL6"]))
    exit_cfg = {
        "tp_rr": float(v.get("tp_rr", 2.0)), "exit_on_signal_flip": bool(v.get("exit_flip", False)),
        "time_stop_1m_bars": int(v.get("time_stop", 0) or 0), "trailing_atr_mult": float(v.get("trail", 0.0) or 0.0),
        "direction": v.get("direction", "both"),
    }
    dirs_by, sfr_by, ref_by, flip_by, sigct_by = {}, {}, {}, {}, {}
    for c in port["watch_coins"]:
        tf = tf_by_coin[c]
        htf_map = None
        ts = sp["params"].get("trend_span")
        if ts:
            span = int(ts[2:])
            htf_map = {ts: map_htf_to_tf(tf["close_t"], htf_by_coin[c]["close_t"], htf_by_coin[c]["c"], span)}
        if sp["kind"] == "random_placebo":
            raise ValueError("placebo not supported in native check")
        dirs_tf, _, _ = build_signal(tf, sp["kind"], sp["params"], htf_map)
        atr = build_signal(tf, sp["kind"], sp["params"], htf_map)[2] if False else None
        # compute stop fracs
        st = sp["stop"]
        floor_bps = max(port["min_stop_bps"] + 0.5, float(st.get("min_bps", 30.5)))
        cap_bps = float(st.get("max_bps", 1500.0))
        if st["mode"] == "fixed":
            b = min(cap_bps, max(floor_bps, st["bps"]))
            sfr_tf = [b / 10000.0] * len(tf["c"])
        elif st["mode"] == "atr":
            from autotrader.backtest_hl import atr_series
            atr = atr_series(tf["h"], tf["l"], tf["c"], sp["params"].get("atr_period", 14))
            sfr_tf = [min(cap_bps, max(floor_bps, st["mult"] * a / cl * 10000.0)) / 10000.0 for a, cl in zip(atr, tf["c"])]
        else:
            from autotrader.backtest_hl import rolling_sigma_bps
            sig = rolling_sigma_bps(tf["c"], 20)
            sfr_tf = [min(cap_bps, max(floor_bps, st.get("mult", 2.0) * s)) / 10000.0 for s in sig]
        aj1 = maps[c]["active_j1"]
        dp = [0] + dirs_tf
        sp_list = [0.0] + sfr_tf
        rp = [0.0] + tf["c"]
        dirs_by[c] = [dp[j1] for j1 in aj1]
        sfr_by[c] = [sp_list[j1] for j1 in aj1]
        ref_by[c] = [rp[j1] for j1 in aj1]
        sigct_by[c] = maps[c]["sigct"]
        if exit_cfg["exit_on_signal_flip"]:
            flip_by[c] = [0] * len(aj1)
    tr, meta = run_portfolio_backtest(
        exec_cd, dirs_by, sfr_by, ref_by, {}, cost, port, exit_cfg=exit_cfg,
        start_idx=0, end_idx=len(exec_cd["BTC"]["t"]), entry_mode=entry_mode,
        coin_max_lev=QC.MAINNET_MAX_LEV, flip_dirs_by_1m=flip_by if exit_cfg["exit_on_signal_flip"] else None,
        sigct_by_1m=sigct_by,
    )
    return summarize_trades(tr, meta), tr


def main():
    t0 = time.time()
    main15 = QC.load_native("main", "15m")
    test15 = QC.load_native("test", "15m")
    common_t = sorted(set.intersection(*(set(main15[c]["t"]) for c in QC.COINS)) & set.intersection(*(set(test15[c]["t"]) for c in QC.COINS)))
    print(f"Native 15m common closed bars: {len(common_t)} from {common_t[0]} to {common_t[-1]}", flush=True)

    exec_m, tf_m, htf_m, map_m = build_native_exec_and_tf("main", "15m", common_t)
    exec_t, tf_t, htf_t, map_t = build_native_exec_and_tf("test", "15m", common_t)

    pre_reg = json.loads((QC.REPORT_DIR / "shortlist_preregistered.json").read_text())
    d_rep = json.loads((QC.REPORT_DIR / "stageD_oos_report.json").read_text())
    m_val = json.loads((QC.REPORT_DIR / "stageC_merged_val.json").read_text())

    # Candidates: all 15m Track A finalists + top 5 TRAIN+VAL-selected 15m configs (pre-OOS selected only)
    cands = []
    seen = set()
    for m in pre_reg["trackA_finalists"]:
        if m["spec"]["tf_ms"] == QC.TF_MS["15m"]:
            cands.append((m["vid"], m["label"], m["spec"], m["variant"], "TrackA"))
            seen.add(m["vid"])
    mv15 = [m for m in m_val if m["spec"]["tf_ms"] == QC.TF_MS["15m"] and not m["train_val"]["halted"] and m["train_val"]["n"] >= 40]
    mv15.sort(key=lambda m: m["train_val"]["t"], reverse=True)
    for m in mv15:
        if m["vid"] not in seen and len(cands) < 10:
            cands.append((m["vid"], m["label"], m["spec"], m["variant"], "PreRegTrainVal15m"))
            seen.add(m["vid"])
    # Also add a canonical 15m EMA 12/48 & 20/100 benchmark
    for fast, slow in ((12, 48), (20, 100)):
        sp = {"kind": "ema_cross", "tf_ms": QC.TF_MS["15m"], "params": {"fast": fast, "slow": slow}, "stop": {"mode": "fixed", "bps": 100}}
        v = {"tp_rr": 2.0, "direction": "both", "watch": "ALL6", "cooldown_min": 10.0}
        cands.append((-100 - fast, f"ema_cross@15m({fast},{slow}) fixed100 tp2", sp, v, "Benchmark15m"))

    results = []
    for vid, label, sp, v, origin in cands:
        s_mm, _ = run_native_candidate(sp, v, exec_m, tf_m, htf_m, map_m, MAINNET_COSTS_BPS)
        s_tt, _ = run_native_candidate(sp, v, exec_t, tf_t, htf_t, map_t, TESTNET_COSTS_BPS)
        s_tm, _ = run_native_candidate(sp, v, exec_m, tf_m, htf_m, map_m, MAINNET_COSTS_BPS)
        # testnet signals on mainnet prices:
        s_tsig_mexec = run_native_candidate(sp, v, exec_m, tf_t, htf_t, map_t, MAINNET_COSTS_BPS)[0]
        # mainnet signals on testnet prices/costs:
        s_msig_texec = run_native_candidate(sp, v, exec_t, tf_m, htf_m, map_m, TESTNET_COSTS_BPS)[0]
        row = {
            "vid": vid, "label": label, "origin": origin,
            "main_sig_main_exec": {k: s_mm.get(k) for k in ("n", "pnl", "pf", "win_rate", "max_dd", "fees")},
            "test_sig_test_exec": {k: s_tt.get(k) for k in ("n", "pnl", "pf", "win_rate", "max_dd", "fees")},
            "test_sig_main_exec": {k: s_tsig_mexec.get(k) for k in ("n", "pnl", "pf", "win_rate", "max_dd")},
            "main_sig_test_exec": {k: s_msig_texec.get(k) for k in ("n", "pnl", "pf", "win_rate", "max_dd")},
        }
        results.append(row)
        print(f"{origin:20s} | {label[:45]:45s} | M/M pnl=${s_mm['pnl']:7.2f} (n={s_mm['n']}) | T/T pnl=${s_tt['pnl']:8.2f} (n={s_tt['n']}) | Tsig->Mexec=${s_tsig_mexec['pnl']:7.2f} | Msig->Texec=${s_msig_texec['pnl']:8.2f}", flush=True)

    out = {
        "window_utc": [str(common_t[0]), str(common_t[-1])], "n_15m_bars": len(common_t), "results": results,
    }
    (QC.REPORT_DIR / "native_hl_crosscheck.json").write_text(json.dumps(out, indent=2))
    print(f"Native crosscheck done in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
