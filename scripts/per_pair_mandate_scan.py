"""Per-pair strategy fit scan on PRE-OOS slices ONLY (TRAIN Sep 1-Oct 25, VAL Oct 25-Nov 25).

Never touches OOS. Goal: match each coin with its own TP-locked strategy/params so
pairs are not forced through one uniform signal, direction, or slot filter.
"""
import bisect
import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hl_quant_common as QC  # noqa: E402
from autotrader.backtest_hl import (  # noqa: E402
    atr_series, build_signal, default_port_cfg, run_portfolio_backtest, summarize_trades,
)
from hl_quant_common import _MappedSeq  # noqa: E402

COINS = QC.COINS

SPECS = [
    ("ema_cross", 3_600_000, {"fast": 9, "slow": 21, "min_adx": 20}),
    ("ema_cross", 3_600_000, {"fast": 12, "slow": 48, "min_adx": 20}),
    ("ema_cross", 900_000, {"fast": 12, "slow": 48}),
    ("ema_cross", 900_000, {"fast": 12, "slow": 48, "min_adx": 20}),
    ("ema_cross", 900_000, {"fast": 5, "slow": 20, "min_adx": 20}),
    ("ema_cross", 300_000, {"fast": 12, "slow": 48}),
    ("ema_cross", 300_000, {"fast": 5, "slow": 20}),
    ("rsi_mr", 300_000, {"rsi_period": 7, "rsi_low": 30, "rsi_high": 70}),
    ("rsi_mr", 300_000, {"rsi_period": 7, "rsi_low": 25, "rsi_high": 75}),
    ("bollinger_mr", 300_000, {"z_period": 20, "z_entry": 2.0}),
    ("bollinger_mr", 300_000, {"z_period": 20, "z_entry": 2.5}),
    ("donchian", 900_000, {"lookback": 20}),
    ("macd_cross", 900_000, {"fast": 12, "slow": 26, "sig_span": 9}),
    ("vol_breakout", 900_000, {"lookback": 20, "vol_lookback": 20, "vol_mult": 2.0}),
    ("vol_breakout", 900_000, {"lookback": 20, "vol_lookback": 20, "vol_mult": 2.5}),
]

STOPS = [
    {"mode": "fixed", "bps": 200},
    {"mode": "fixed", "bps": 120},
    {"mode": "atr", "mult": 2.0, "min_bps": 60, "max_bps": 350},
]


def variants_for(tf_ms, kind):
    out = []
    for direction in ("both", "short", "long"):
        for tp_rr in (1.5, 2.0, 3.0):
            out.append({"tp_rr": tp_rr, "direction": direction, "exit_flip": False, "cooldown_min": 10})
    if tf_ms >= 900_000 and kind in ("ema_cross", "macd_cross"):
        for direction in ("both", "short", "long"):
            for tp_rr in (4.0, 99.0):
                out.append({"tp_rr": tp_rr, "direction": direction, "exit_flip": True, "cooldown_min": 0})
    return out


def eval_custom(coin, kind, tf_ms, params, stop_spec, v, mode, mo, a, b, port_ov):
    t_1m = QC.G["CD"]["BTC"]["t"]
    tf = QC.G["TF"][(coin, tf_ms)]
    atr_tf = atr_series(tf["h"], tf["l"], tf["c"], 14)
    if kind == "vol_breakout":
        nb = params["lookback"]
        vlook = params.get("vol_lookback", 20)
        vmin = params["vol_mult"]
        dirs = [0] * len(tf["c"])
        for i in range(max(nb, vlook, 50) + 3, len(dirs)):
            vmean = sum(tf["v"][i - vlook:i]) / vlook
            if vmean <= 0 or tf["v"][i] < vmin * vmean:
                continue
            hh = max(tf["h"][i - nb:i])
            ll = min(tf["l"][i - nb:i])
            dirs[i] = 1 if tf["c"][i] > hh else (-1 if tf["c"][i] < ll else 0)
    else:
        dirs, _, _ = build_signal(tf, kind, params)
    port = default_port_cfg()
    port.update(port_ov)
    exit_cfg = {"tp_rr": float(v["tp_rr"]), "exit_on_signal_flip": bool(v["exit_flip"]),
                "time_stop_1m_bars": 0, "trailing_atr_mult": 0.0, "direction": v["direction"],
                "maker_tp": (mode == "maker")}
    events = [None] * b
    close_t = tf["close_t"]
    nz = [i for i, d in enumerate(dirs) if d]
    sct_list = [close_t[i] for i in nz]
    lo = bisect.bisect_left(sct_list, t_1m[a] - 60000)
    hi = bisect.bisect_left(sct_list, t_1m[b - 1] + 1)
    closes_tf = tf["c"]
    sfrac = stop_spec["bps"] / 10000.0 if stop_spec["mode"] == "fixed" else None
    for idx in range(lo, hi):
        j = nz[idx]
        sct = close_t[j]
        k = (sct - t_1m[0]) // 60000
        if k < a or k >= b or sct > t_1m[k]:
            k = bisect.bisect_left(t_1m, sct)
        if k < a or k >= b:
            continue
        if sfrac is not None:
            sf = sfrac
        else:
            sf = min(stop_spec.get("max_bps", 350.0), max(stop_spec.get("min_bps", 60.0), stop_spec["mult"] * atr_tf[j] / closes_tf[j] * 10000.0)) / 10000.0
        ev = (coin, dirs[j], sf, closes_tf[j], sct)
        events[k] = (events[k] or []) + [ev]
    flip_map = None
    if v["exit_flip"]:
        full_jc1 = []
        for k in range(a, b):
            j = bisect.bisect_right(close_t, t_1m[k]) - 1
            full_jc1.append(j + 1)
        # Map k -> index in ([0] + dirs) via wrapper
        class _IdxMap:
            def __init__(self, d, jcs):
                self.d = [0] + d
                self.jcs = jcs
            def __getitem__(self, k):
                return self.d[self.jcs[k]]
            def __len__(self):
                return len(self.jcs)
        flip_map = {coin: _IdxMap(dirs, full_jc1)}
    cost = dict(QC.COST_MODES["mainnet"])
    tr, meta = run_portfolio_backtest(
        QC.G["CD"], {}, {}, {}, {}, cost, port, exit_cfg=exit_cfg,
        start_idx=a, end_idx=b, entry_mode=mode, maker_offset_bps=mo,
        flip_dirs_by_1m=flip_map, events_override=events,
    )
    return summarize_trades(tr, meta, port_cap=float(port["virtual_capital_usd"]))


def eval_task(task):
    coin, kind, tf_ms, params, stop_spec = task
    port_ov = {
        "watch_coins": [coin], "max_open_positions": 1, "correlation_clusters": {},
        "cluster_max_positions": 99, "daily_loss_limit_usd": 0, "max_drawdown_usd": 40.0,
        "risk_per_trade_usd": 1.2, "max_risk_per_trade_usd": 2.0,
    }
    slices = QC.G["SLICES"]
    rows = []
    for v in variants_for(tf_ms, kind):
        for mode, mo in (("taker", 1.0), ("maker", 0.0)):
            res = {}
            for sname in ("train", "val"):
                a, b = slices[sname]
                if kind == "vol_breakout":
                    s = eval_custom(coin, kind, tf_ms, params, stop_spec, v, mode, mo, a, b, port_ov)
                else:
                    s = QC.run_single_config(
                        {"kind": kind, "tf_ms": tf_ms, "params": dict(params), "stop": stop_spec},
                        dict(v, watch="ALL6", maker_tp=(mode == "maker")), a, b, cost_mode="mainnet", entry_mode=mode,
                        maker_offset_bps=mo, port_overrides=port_ov,
                    )
                res[sname] = {k: s.get(k) for k in ("pnl", "n", "t_stat", "pf", "max_dd", "halted_dd", "win_rate")}
            rows.append({"coin": coin, "kind": kind, "tf_ms": tf_ms, "params": params,
                         "stop": stop_spec, "variant": v, "entry_mode": mode, "maker_offset_bps": mo,
                         "train": res["train"], "val": res["val"]})
    return coin, rows


def main():
    t0 = time.time()
    QC.init_shared()  # once before fork -> shared copy-on-write memory
    tasks = []
    for coin in COINS:
        for kind, tf_ms, params in SPECS:
            for stop_spec in STOPS:
                tasks.append((coin, kind, tf_ms, params, stop_spec))
    ctx = mp.get_context("fork")
    with ctx.Pool(processes=8) as pool:
        batches = pool.map(eval_task, tasks)
    results = {c: [] for c in COINS}
    for coin, rows in batches:
        results[coin].extend(rows)
    out_path = QC.REPORT_DIR / "per_pair_tv_scan.json"
    out_path.write_text(json.dumps({"note": "PRE-OOS ONLY: TRAIN Sep1-Oct25, VAL Oct25-Nov25. daily_loss_limit=0, max_dd=$40, per-coin isolated", "results": results}))
    print(f"Scan done in {time.time()-t0:.0f}s -> {out_path}")
    for c in COINS:
        rows = results[c]
        both_pos = [r for r in rows if (r["train"]["pnl"] or 0) > 0 and (r["val"]["pnl"] or 0) > 0
                    and (r["train"]["n"] or 0) >= 15 and (r["val"]["n"] or 0) >= 8
                    and not r["train"]["halted_dd"] and not r["val"]["halted_dd"]]
        both_pos.sort(key=lambda r: (r["train"]["pnl"] + r["val"]["pnl"]), reverse=True)
        print(f"\n=== {c}: {len(both_pos)}/{len(rows)} positive on BOTH TR & VAL (unhalted, n>=15/8) ===")
        for r in both_pos[:8]:
            v = r["variant"]
            st = r["stop"]
            st_s = f"{st['mode']}{st.get('bps', st.get('mult')):g}"
            lbl = f"{r['kind']}@{r['tf_ms']//60000}m {r['params']} st={st_s} tp={v['tp_rr']:g}{'/flip' if v['exit_flip'] else ''} {v['direction']} [{r['entry_mode']}{r['maker_offset_bps']:g}]"
            print(f"  TV ${r['train']['pnl']+r['val']['pnl']:6.2f} | TR ${r['train']['pnl']:6.2f} (n={r['train']['n']}, pf={r['train']['pf']:.2f}, dd={r['train']['max_dd']:.1f}) | VAL ${r['val']['pnl']:6.2f} (n={r['val']['n']}, pf={r['val']['pf']:.2f}, dd={r['val']['max_dd']:.1f}) | {lbl}")


if __name__ == "__main__":
    main()
