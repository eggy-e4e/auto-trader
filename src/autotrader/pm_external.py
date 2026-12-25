"""External bookmaker-fair signal for Polymarket 3-way soccer (fade crowd bias).

Benchmark is external bookmaker odds (football-data.co.uk fixtures.csv), de-vigged
per leg using the more conservative (lower) fair probability of the bookmaker
average and Bet365. Zero Poisson weight — the bot only bids when Polymarket's
price is below sharp bookmaker consensus fair by at least the entry edge.
"""
import csv
import io
import json
import math
from datetime import datetime, timezone

from .config import DATA_DIR
from .models.soccer import norm_team
from .paper_pm import _extract_team_from_win_q, _split_event_title
from .polymarket.client import fetch_series_moneylines, get_books
from .util import get_text, parse_iso, utc_iso

FD_FIXTURES_URL = "https://www.football-data.co.uk/fixtures.csv"
LOCAL_TEAM_ALIASES = {
    "qpr": "queens park rangers",
    "west brom": "west bromwich albion",
    "wba": "west bromwich albion",
}


def team_key(name):
    k = norm_team(name)
    return LOCAL_TEAM_ALIASES.get(k, k)


def teams_match(a, b):
    ka, kb = team_key(a), team_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    ta, tb = set(ka.split()), set(kb.split())
    return ta.issubset(tb) or tb.issubset(ta)


def _novig(h, d, a):
    try:
        oh, od, oa = float(h), float(d), float(a)
    except (TypeError, ValueError):
        return None
    if min(oh, od, oa) <= 1.01:
        return None
    ih, id_, ia = 1.0 / oh, 1.0 / od, 1.0 / oa
    s = ih + id_ + ia
    if s < 0.98 or s > 1.40:
        return None
    return (ih / s, id_ / s, ia / s)


def _fixture_dt(date_str, time_str):
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%y %H:%M", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(f"{(date_str or '').strip()} {(time_str or '').strip()}".strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_fixtures_odds(text):
    by_div = {}
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "HomeTeam" not in reader.fieldnames or "AvgH" not in reader.fieldnames:
        return by_div
    for r in reader:
        div = (r.get("Div") or "").strip()
        home, away = (r.get("HomeTeam") or "").strip(), (r.get("AwayTeam") or "").strip()
        if not div or not home or not away:
            continue
        avg_f = _novig(r.get("AvgH"), r.get("AvgD"), r.get("AvgA"))
        b365_f = _novig(r.get("B365H"), r.get("B365D"), r.get("B365A"))
        base = avg_f or b365_f
        if base is None:
            continue
        fair = list(base)
        if avg_f is not None and b365_f is not None:
            fair = [min(a, b) for a, b in zip(avg_f, b365_f)]
        fdt = _fixture_dt(r.get("Date"), r.get("Time"))
        by_div.setdefault(div, []).append({
            "div": div, "home": home, "away": away,
            "home_key": team_key(home), "away_key": team_key(away),
            "fixture_dt": fdt, "date": r.get("Date"), "time": r.get("Time"),
            "fair": {"home": fair[0], "draw": fair[1], "away": fair[2]},
            "avg_fair": {"home": base[0], "draw": base[1], "away": base[2]},
        })
    return by_div


def load_external_odds(max_age_hours=6, stale_block_hours=24, cache_path=None, url=FD_FIXTURES_URL, fetcher=None, now_ts=None):
    import time
    now_ts = time.time() if now_ts is None else now_ts
    cache_path = cache_path or (DATA_DIR / "cache" / "football_data_fixtures.csv")
    meta_path = cache_path.with_suffix(".meta.json")
    fetched_at = 0.0
    if meta_path.exists():
        try:
            fetched_at = float(json.loads(meta_path.read_text(encoding="utf-8")).get("fetched_at", 0.0))
        except Exception:
            fetched_at = 0.0

    from_cache = True
    err = None
    text = None
    if cache_path.exists() and fetched_at and now_ts - fetched_at < max_age_hours * 3600:
        try:
            text = cache_path.read_text(encoding="utf-8")
        except Exception:
            text = None

    if text is None:
        from_cache = False
        fetcher = fetcher or (lambda u: get_text(u, timeout=20))
        try:
            raw = fetcher(url)
            if raw and "HomeTeam" in raw.splitlines()[0] and "AvgH" in raw.splitlines()[0]:
                text = raw
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_path.with_suffix(".csv.tmp")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(cache_path)
                fetched_at = now_ts
                meta_path.write_text(json.dumps({"fetched_at": fetched_at}), encoding="utf-8")
            else:
                err = "unexpected CSV header"
                text = None
        except Exception as e:
            err = str(e)[:120]
            text = None

    if text is None and cache_path.exists():
        try:
            text = cache_path.read_text(encoding="utf-8")
        except Exception:
            text = None

    age_hours = (now_ts - fetched_at) / 3600.0 if fetched_at else 1e9
    stale = (fetched_at <= 0) or (age_hours > stale_block_hours)
    by_div = parse_fixtures_odds(text) if text else {}
    meta = {
        "fetched_at": utc_iso() if fetched_at else None,
        "age_hours": round(age_hours, 2),
        "stale": stale,
        "from_cache": from_cache,
        "error": err,
    }
    return by_div, meta


def find_external_fixture(by_div, div, home_name, away_name, game_start_iso):
    gdt = parse_iso(game_start_iso) if game_start_iso else None
    for row in by_div.get(div, []):
        if not (teams_match(row["home"], home_name) and teams_match(row["away"], away_name)):
            continue
        if gdt is not None and row["fixture_dt"] is not None:
            if abs((row["fixture_dt"] - gdt).total_seconds()) > 36 * 3600:
                continue
        return row
    return None


def build_external_fair_candidates(conn, pm_cfg, odds_loader=None):
    now = datetime.now(timezone.utc)
    min_edge = float(pm_cfg.get("external_min_edge", 0.02))
    cancel_min_edge = float(pm_cfg.get("external_cancel_min_edge", 0.01))
    target_stake = float(pm_cfg.get("external_stake_usd", 2.0))
    lo = float(pm_cfg.get("external_price_band_min", 0.08))
    hi = float(pm_cfg.get("external_price_band_max", 0.80))
    series_div = pm_cfg.get("external_series_div") or {}

    loader = odds_loader or (lambda: load_external_odds(
        max_age_hours=float(pm_cfg.get("external_odds_refresh_hours", 6)),
        stale_block_hours=float(pm_cfg.get("external_max_odds_age_hours", 24)),
    ))
    by_div, meta = loader()

    soccer_raw = {}
    for league, div in series_div.items():
        sid = (pm_cfg.get("soccer_series") or {}).get(league)
        if not sid:
            continue
        for m in fetch_series_moneylines(str(sid)):
            soccer_raw[m["condition_id"]] = (league, div, m)

    groups = {}
    token_ids = []
    for _, (league, div, m) in soccer_raw.items():
        groups.setdefault((league, div, m["match_key"]), []).append(m)
        token_ids.append(m["token_ids"][0])

    books = get_books(token_ids) if token_ids else {}
    candidates = []
    skip_notes = []

    for (league, div, mk), ms in groups.items():
        base_m = ms[0]
        gst = base_m["game_start"]
        gdt = parse_iso(gst) if gst else None
        mins_to = (gdt - now).total_seconds() / 60.0 if gdt else -1
        if mins_to < pm_cfg.get("min_minutes_to_start_for_entry", 60) or mins_to > 14 * 24 * 60:
            continue
        home_name, away_name = _split_event_title(base_m["event_title"])
        if not home_name:
            skip_notes.append(f"could not parse teams: {base_m['event_title']}")
            continue
        fx = find_external_fixture(by_div, div, home_name, away_name, gst)
        pm_mids = {}
        for m in ms:
            b = books.get(str(m["token_ids"][0]), {})
            if b.get("best_bid") is not None and b.get("best_ask") is not None:
                pm_mids[m["condition_id"]] = (float(b["best_bid"]) + float(b["best_ask"])) / 2.0
        pm_mid_sum = sum(pm_mids.values()) if len(pm_mids) == len(ms) else 0.0

        for m in ms:
            q_low = m["question"].lower()
            tid = str(m["token_ids"][0])
            b = books.get(tid, {})
            bb, ba = b.get("best_bid"), b.get("best_ask")
            if bb is None or ba is None:
                continue
            bb, ba = float(bb), float(ba)
            spread = round(b.get("spread") if b.get("spread") is not None else (ba - bb), 4)
            if "end in a draw" in q_low:
                role = "draw"
            else:
                tn = _extract_team_from_win_q(m["question"])
                if tn and teams_match(tn, home_name):
                    role = "home"
                elif tn and teams_match(tn, away_name):
                    role = "away"
                else:
                    continue
            sharp_fair = float(fx["fair"][role]) if fx else None
            tick = float(m.get("tick") or 0.01)
            limit_price = round(min(ba - tick, bb + tick), 4)
            limit_price = round(math.floor((limit_price + 1e-9) / tick) * tick, 4)
            min_sh = max(int(m.get("min_shares") or 0), int(pm_cfg["min_shares"]))
            raw_sh = max(min_sh, int(math.ceil(target_stake / limit_price - 1e-9)))
            cap_sh = int(math.floor(float(pm_cfg["max_stake_usd"]) / limit_price + 1e-9))
            shares = float(min(raw_sh, cap_sh)) if cap_sh >= min_sh else float(min_sh)
            stake = round(shares * limit_price, 4)

            block = None
            if meta.get("stale") or sharp_fair is None:
                block = "external bookmaker odds stale/unavailable" if meta.get("stale") else "no external bookmaker odds for fixture"
            elif limit_price < lo or limit_price > hi:
                block = f"price {limit_price:.3f} outside external entry band [{lo:.2f}, {hi:.2f}]"
            elif spread > float(pm_cfg.get("max_spread", 0.03)) + 1e-9:
                block = f"spread {spread:.3f} exceeds {pm_cfg.get('max_spread', 0.03)}"

            pm_mid = round(pm_mids[m["condition_id"]] / pm_mid_sum, 4) if pm_mid_sum > 0 and m["condition_id"] in pm_mids else round((bb + ba) / 2.0, 4)
            edge = round(sharp_fair - limit_price, 4) if sharp_fair is not None else 0.0
            candidates.append({
                "league": league, "match_key": mk, "event_id": m.get("event_id", ""),
                "neg_risk": m.get("neg_risk", False), "market_id": m["market_id"],
                "condition_id": m["condition_id"], "token_id": tid, "tick": tick,
                "question": m["question"], "outcome": "Yes",
                "price": limit_price, "limit_price": limit_price, "shares": shares, "stake": stake,
                "best_ask": ba, "spread": spread, "liquidity": m.get("liquidity") or 0.0,
                "game_start": gst, "minutes_to_start": mins_to, "rules_known": True,
                "rules_note": f"Sharp fair {sharp_fair*100:.1f}% vs PM mid {pm_mid*100:.1f}%" if sharp_fair is not None else "",
                "model_prob": round(sharp_fair, 4) if sharp_fair is not None else 0.0,
                "raw_model_prob": round(sharp_fair, 4) if sharp_fair is not None else 0.0,
                "market_fair_prob": pm_mid,
                "crowd_premium": round(pm_mid - sharp_fair, 4) if sharp_fair is not None else 0.0,
                "edge": edge, "signal_block": block,
                "min_edge": min_edge, "cancel_min_edge": cancel_min_edge,
                "ref_source": "bookmaker_avg_b365_min",
            })
    return candidates, skip_notes, meta
