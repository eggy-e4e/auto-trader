"""Fetch and cache historical candles + funding for HL quant research ($0 public data, no keys)."""
import gzip
import io
import json
import math
import pickle
import statistics
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from hyperliquid.info import Info
import hyperliquid.utils.constants as C

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "backtest_cache"
CACHE.mkdir(parents=True, exist_ok=True)

SYMBOLS = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT", "NEAR": "NEARUSDT", "HYPE": "HYPEUSDT", "XMR": "XMRUSDT"}
MONTHS = ["2026-08", "2026-09", "2026-10", "2026-11"]
START_MS = int(datetime(2026, 8, 25, tzinfo=timezone.utc).timestamp() * 1000)


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "auto-trader-research/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_month_zip(sym, month):
    url = f"https://data.binance.vision/data/futures/um/monthly/klines/{sym}/1m/{sym}-1m-{month}.zip"
    raw = http_get(url)
    z = zipfile.ZipFile(io.BytesIO(raw))
    text = z.read(z.namelist()[0]).decode()
    rows = []
    for line in text.splitlines():
        parts = line.split(",")
        if parts[0] == "open_time":
            continue
        t = int(parts[0])
        if t > 10**14:
            t //= 1000
        rows.append((t, float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4]), float(parts[5])))
    return rows


def fetch_binance_1m(coin, sym):
    cache_file = CACHE / f"binance_perp_1m_{coin}.pkl"
    now_ms = int(time.time() * 1000)
    last_closed_min = (now_ms // 60000) * 60000 - 60000
    if cache_file.exists():
        with cache_file.open("rb") as f:
            cached = pickle.load(f)
        if cached["t"] and cached["t"][-1] >= last_closed_min - 5 * 60000 and cached["t"][0] <= START_MS:
            return cached
    month_start_ms = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
    all_rows = []
    for r in ThreadPoolExecutor(max_workers=4).map(lambda m: fetch_month_zip(sym, m), MONTHS):
        all_rows.extend(r)
    cur = month_start_ms
    while cur <= last_closed_min:
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={sym}&interval=1m&startTime={cur}&endTime={last_closed_min}&limit=1500"
        batch = json.loads(http_get(url).decode())
        if not batch:
            break
        for b in batch:
            t = int(b[0])
            if t <= last_closed_min:
                all_rows.append((t, float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])))
        nxt = int(batch[-1][0]) + 60000
        if nxt <= cur:
            break
        cur = nxt
        time.sleep(0.26)
    dedup = {r[0]: r for r in all_rows if START_MS <= r[0] <= last_closed_min}
    ts = sorted(dedup.keys())
    out = {
        "t": ts,
        "o": [dedup[t][1] for t in ts],
        "h": [dedup[t][2] for t in ts],
        "l": [dedup[t][3] for t in ts],
        "c": [dedup[t][4] for t in ts],
        "v": [dedup[t][5] for t in ts],
    }
    tmp = cache_file.with_suffix(".tmp")
    with tmp.open("wb") as f:
        pickle.dump(out, f, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(cache_file)
    return out


def fetch_hl_candles(env_label, base_url, coins):
    info = Info(base_url, skip_ws=True)
    now_ms = int(time.time() * 1000)
    out = {}
    for iv, ms in [("15m", 900000), ("5m", 300000), ("1m", 60000)]:
        for coin in coins:
            f = CACHE / f"hl_{env_label}_{iv}_{coin}.pkl"
            cs = info.candles_snapshot(coin, iv, now_ms - 5000 * ms, now_ms)
            closed = [c for c in cs if int(c["t"]) + ms <= now_ms]
            d = {
                "t": [int(c["t"]) for c in closed],
                "o": [float(c["o"]) for c in closed],
                "h": [float(c["h"]) for c in closed],
                "l": [float(c["l"]) for c in closed],
                "c": [float(c["c"]) for c in closed],
                "v": [float(c["v"]) for c in closed],
            }
            with f.open("wb") as fh:
                pickle.dump(d, fh, protocol=pickle.HIGHEST_PROTOCOL)
            out[(iv, coin)] = d
        time.sleep(0.1)
    return out


def fetch_funding(info_main, coin, start_ms, end_ms):
    f = CACHE / f"hl_main_funding_{coin}.pkl"
    now_ms = int(time.time() * 1000)
    if f.exists():
        with f.open("rb") as fh:
            cached = pickle.load(fh)
        if cached.get("fetched_t", 0) > now_ms - 3600_000 and cached.get("t0", 0) <= start_ms:
            return cached["map"]
    res = {}
    cur = start_ms
    step = 14 * 86400_000
    while cur < end_ms:
        end_w = min(cur + step, end_ms)
        try:
            rows = info_main.funding_history(coin, cur, end_w)
            for r in rows:
                res[int(r["time"])] = float(r["fundingRate"])
        except Exception as e:
            print(f"funding fetch err {coin}: {e}")
        cur = end_w
        time.sleep(0.12)
    with f.open("wb") as fh:
        pickle.dump({"fetched_t": now_ms, "t0": start_ms, "map": res}, fh)
    return res


def corr(a, b):
    ma, mb = statistics.mean(a), statistics.mean(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((y - mb) ** 2 for y in b))
    return num / (da * db) if da > 0 and db > 0 else 0.0


def main():
    t0 = time.time()
    print("Fetching Binance perp 1m klines (Aug 25 -> now)...", flush=True)
    bn = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {coin: ex.submit(fetch_binance_1m, coin, sym) for coin, sym in SYMBOLS.items()}
        for coin, fut in futs.items():
            d = fut.result()
            bn[coin] = d
            print(f"  {coin}: {len(d['t'])} bars, first={datetime.fromtimestamp(d['t'][0]/1000, tz=timezone.utc)} last={datetime.fromtimestamp(d['t'][-1]/1000, tz=timezone.utc)}", flush=True)

    info_main = Info(C.MAINNET_API_URL, skip_ws=True)
    info_test = Info("https://api.hyperliquid-testnet.xyz", skip_ws=True)
    print("Fetching HL mainnet & testnet native candles...", flush=True)
    hl_m = fetch_hl_candles("main", C.MAINNET_API_URL, list(SYMBOLS.keys()))
    hl_t = fetch_hl_candles("test", "https://api.hyperliquid-testnet.xyz", list(SYMBOLS.keys()))

    print("Fetching HL mainnet hourly funding...", flush=True)
    end_f = int(time.time() * 1000)
    fmaps = {}
    for coin in SYMBOLS:
        fmaps[coin] = fetch_funding(info_main, coin, START_MS, end_f)
        rates = list(fmaps[coin].values())
        print(f"  funding {coin}: {len(rates)} hourly pts, mean={statistics.mean(rates)*10000:.3f}bp/h, median={statistics.median(rates)*10000:.3f}bp/h" if rates else f"  funding {coin}: NONE", flush=True)
    with (CACHE / "hl_main_funding_all.pkl").open("wb") as f:
        pickle.dump(fmaps, f)

    print("\nData fidelity checks:", flush=True)
    for coin in SYMBOLS:
        d = bn[coin]
        bmap = {t: c for t, c in zip(d["t"], d["c"])}
        hl15 = hl_m[("15m", coin)]
        # compare 15m returns between HL native 15m close and Binance 1m close at same close timestamp
        common_t = [t for t in hl15["t"] if (t + 900000) in bmap and t in [x - 900000 for x in []]]
        # build lookup of hl15 close by close time
        hl_close_by_ct = {t + 900000: c for t, c in zip(hl15["t"], hl15["c"])}
        cts = sorted(set(hl_close_by_ct) & set(bmap))
        basis_bps = [(bmap[ct] / hl_close_by_ct[ct] - 1) * 10000 for ct in cts]
        # returns correlation on consecutive common 15m closes
        rh, rb = [], []
        for a, b in zip(cts, cts[1:]):
            if b - a == 900000:
                rh.append(math.log(hl_close_by_ct[b] / hl_close_by_ct[a]))
                rb.append(math.log(bmap[b] / bmap[a]))
        # testnet vs mainnet 15m
        tmap_c = {t + 900000: c for t, c in zip(hl_t[("15m", coin)]["t"], hl_t[("15m", coin)]["c"])}
        tcts = sorted(set(tmap_c) & set(hl_close_by_ct))
        th, tt = [], []
        for a, b in zip(tcts, tcts[1:]):
            if b - a == 900000:
                th.append(math.log(hl_close_by_ct[b] / hl_close_by_ct[a]))
                tt.append(math.log(tmap_c[b] / tmap_c[a]))
        t_basis = [(tmap_c[ct] / hl_close_by_ct[ct] - 1) * 10000 for ct in tcts]
        print(f"  {coin:4s}: Binance15m-vs-HLmain 15m ret corr={corr(rh, rb):.4f} mean|basis|={statistics.mean(abs(x) for x in basis_bps):.2f}bp | HL TESTNET-vs-HLmain 15m ret corr={corr(th, tt) if len(th)>10 else float('nan'):.4f} mean|basis|={statistics.mean(abs(x) for x in t_basis) if t_basis else float('nan'):.1f}bp p95|basis|={sorted(abs(x) for x in t_basis)[int(len(t_basis)*0.95)] if t_basis else float('nan'):.1f}bp", flush=True)

    print(f"All data cached in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
