import math
import re
from datetime import datetime, timezone
from pathlib import Path

from . import storage
from .config import DATA_DIR
from .models.soccer import SoccerPoisson, norm_team
from .models.tennis import TennisElo, norm_name, surface_from_text
from .polymarket.client import fetch_series_moneylines, fetch_tag_moneylines, get_books, get_market_by_id
from .polymarket.rules import classify_tennis_rules
from .risk.polymarket import compute_shares, evaluate_bet
from .util import get_text, parse_iso, utc_iso, utc_now

HF_ATP_2026_URL = "https://huggingface.co/datasets/minmaxxxer/atp-wta-matches-with-odds/resolve/main/atp_matches_2026.csv"


def _fetch_hf_2026_csv(url=HF_ATP_2026_URL):
    cache_dir = DATA_DIR / "cache" / "tennis_hf"
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "atp_matches_2026.csv"
    now_ts = datetime.now(timezone.utc).timestamp()
    if path.exists() and now_ts - path.stat().st_mtime < 12 * 3600:
        return path
    try:
        text = get_text(url, timeout=40)
        if "tourney_date" in text[:200] and len(text) > 100_000:
            tmp = path.with_suffix(".csv.tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
    except Exception:
        pass
    return path if path.exists() else None


def _today_prefix():
    return utc_now().strftime("%Y-%m-%d")


def _load_models(cfg):
    pm = cfg["polymarket"]
    soc = SoccerPoisson()
    for div in ("E0", "SP1", "D1", "I1", "F1"):
        soc.fit(div)
    ten = TennisElo()
    hf_csv = _fetch_hf_2026_csv(pm.get("tennis_hf_2026_url", HF_ATP_2026_URL)) if pm.get("tennis_hf_enabled", True) else None
    ten.train_from_dir(pm["tennis_csv_dir"], surface_blend=pm.get("tennis_surface_blend", 0.0), hf_2026_csv=hf_csv)
    return soc, ten


def _pm_portfolio(conn, pm_cfg, books):
    rows = conn.execute("SELECT * FROM pm_orders WHERE status IN ('OPEN','FILLED')").fetchall()
    open_exp = sum(r["stake"] for r in rows)
    match_exp = {}
    filled_cnt = 0
    unrealized = 0.0
    for r in rows:
        match_exp[r["match_key"]] = match_exp.get(r["match_key"], 0.0) + r["stake"]
        if r["status"] == "FILLED":
            filled_cnt += 1
            b = books.get(r["token_id"], {})
            mark = b.get("best_bid") or r["price"]
            unrealized += r["shares"] * mark - r["stake"]
    day = _today_prefix()
    realized_all = conn.execute("SELECT COALESCE(SUM(pnl),0) FROM pm_orders WHERE status='SETTLED'").fetchone()[0]
    realized_day = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) FROM pm_orders WHERE status='SETTLED' AND settled_at LIKE ?",
        (day + "%",),
    ).fetchone()[0]
    eq = pm_cfg["bankroll_initial_usd"] + realized_all + unrealized
    peak = max(float(storage.kv_get(conn, "pm_peak_equity", pm_cfg["bankroll_initial_usd"])), eq)
    storage.kv_set(conn, "pm_peak_equity", peak)
    return {
        "open_exposure_total": open_exp,
        "match_exposure": match_exp,
        "open_count": filled_cnt,
        "daily_realized_pnl": realized_day,
        "equity": eq,
        "peak_equity": peak,
        "realized_pnl": realized_all,
        "unrealized_pnl": unrealized,
    }


def maintain_pm(conn, cfg):
    pm_cfg = cfg["polymarket"]
    rows = conn.execute("SELECT * FROM pm_orders WHERE status IN ('OPEN','FILLED')").fetchall()
    if not rows:
        return
    books = get_books([r["token_id"] for r in rows])
    market_cache = {}

    def get_gm(mid):
        if mid not in market_cache:
            try:
                market_cache[mid] = get_market_by_id(mid)
            except Exception:
                market_cache[mid] = None
        return market_cache[mid]

    now = utc_now()
    cutoff_min = pm_cfg["cancel_unfilled_minutes_before_start"]
    for r in rows:
        b = books.get(r["token_id"], {})
        gm_ts = parse_iso(r["game_start"])
        mins_to_start = (gm_ts - now).total_seconds() / 60.0 if gm_ts else None

        if r["status"] == "OPEN":
            if mins_to_start is not None and mins_to_start <= cutoff_min:
                conn.execute("UPDATE pm_orders SET status='CANCELED', settled_at=? WHERE id=?", (utc_iso(), r["id"]))
                storage.log_signal(conn, "pm", r["id"], "CANCEL_ORDER", "within lineup/kickoff cutoff window", r["question"])
                continue
            gm = get_gm(r["market_id"])
            if gm and (gm.get("closed") or not gm.get("acceptingOrders", True)):
                conn.execute("UPDATE pm_orders SET status='CANCELED', settled_at=? WHERE id=?", (utc_iso(), r["id"]))
                continue
            bb, ba = b.get("best_bid"), b.get("best_ask")
            # maker fill only when price trades through our resting limit (conservative queue model)
            if (bb is not None and bb > r["limit_price"] + 1e-9) or (ba is not None and ba < r["limit_price"] - 1e-9):
                conn.execute("UPDATE pm_orders SET status='FILLED', filled_at=? WHERE id=?", (utc_iso(), r["id"]))
                storage.log_signal(conn, "pm", r["id"], "PAPER_FILL", f"filled at {r['limit_price']}", r["question"])
        elif r["status"] == "FILLED":
            if mins_to_start is not None and mins_to_start <= 0 and r["close_prob"] is None:
                bb, ba = b.get("best_bid"), b.get("best_ask")
                close_p = ((bb + ba) / 2) if (bb is not None and ba is not None) else r["price"]
                conn.execute("UPDATE pm_orders SET close_prob=?, clv=? WHERE id=?", (close_p, round(close_p - r["price"], 5), r["id"]))
            if mins_to_start is not None and mins_to_start <= -60:
                gm = get_gm(r["market_id"])
                if gm and gm.get("closed"):
                    prices = gm.get("outcomePrices")
                    import json as _json
                    if isinstance(prices, str):
                        prices = _json.loads(prices)
                    outcomes = gm.get("outcomes")
                    if isinstance(outcomes, str):
                        outcomes = _json.loads(outcomes)
                    idx = next((i for i, o in enumerate(outcomes or []) if o.lower() == (r["outcome"] or "").lower()), 0)
                    sp = float(prices[idx])
                    pnl = round(r["shares"] * (sp - r["price"]), 4)
                    conn.execute(
                        "UPDATE pm_orders SET status='SETTLED', settle_price=?, pnl=?, settled_at=? WHERE id=?",
                        (sp, pnl, utc_iso(), r["id"]),
                    )
                    storage.log_signal(conn, "pm", r["id"], "SETTLE", f"pnl ${pnl:+.3f}", r["question"])
    conn.commit()


def _extract_team_from_win_q(q):
    m = re.match(r"^Will (.+?) win on ", q or "", re.I)
    return m.group(1) if m else None


def _split_event_title(title):
    t = title.split(" - ")[0].strip()
    for sep in (" vs. ", " vs ", " - "):
        if sep in t:
            a, b = t.split(sep, 1)
            return a.strip(), b.strip()
    return None, None


def group_fair_probs(books, group_tids):
    """Overround-normalized mid probabilities for mutually-exclusive legs. None if any leg lacks a book."""
    mids = []
    for tid in group_tids:
        b = books.get(str(tid), {})
        bb, ba = b.get("best_bid"), b.get("best_ask")
        if bb is None or ba is None:
            return None
        mids.append((float(bb) + float(ba)) / 2.0)
    s = sum(mids)
    if s <= 1e-9:
        return None
    return [m / s for m in mids]


def signal_fields(raw_mp, mfair, limit_price, pm_cfg):
    w_mf = float(pm_cfg.get("market_fair_weight", 0.70))
    blended = w_mf * mfair + (1.0 - w_mf) * raw_mp
    block = None
    lo = float(pm_cfg.get("entry_price_band_min", 0.20))
    hi = float(pm_cfg.get("entry_price_band_max", 0.80))
    max_div = float(pm_cfg.get("max_model_market_divergence", 0.20))
    if limit_price < lo or limit_price > hi:
        block = f"price {limit_price:.3f} outside entry band [{lo:.2f}, {hi:.2f}]"
    elif abs(raw_mp - mfair) > max_div + 1e-9:
        block = f"raw model {raw_mp:.3f} diverges from market fair {mfair:.3f} by >{max_div:.2f} (likely model error)"
    return {
        "model_prob": round(blended, 4),
        "raw_model_prob": round(raw_mp, 4),
        "market_fair_prob": round(mfair, 4),
        "edge": round(blended - limit_price, 4),
        "signal_block": block,
    }


def build_pm_candidates(conn, cfg, soc=None, ten=None):
    pm_cfg = cfg["polymarket"]
    if soc is None or ten is None:
        soc, ten = _load_models(cfg)
    now = utc_now()

    soccer_raw = {}
    for league, sid in pm_cfg["soccer_series"].items():
        for m in fetch_series_moneylines(sid):
            soccer_raw[m["condition_id"]] = (league, m)

    tennis_raw = {}
    for m in fetch_series_moneylines(pm_cfg["tennis_series_id"]):
        tennis_raw[m["condition_id"]] = m
    try:
        for m in fetch_tag_moneylines(864):
            tennis_raw.setdefault(m["condition_id"], m)
    except Exception:
        pass

    token_ids = []
    prepped = []

    # Soccer 3-way groups
    groups = {}
    for league, m in soccer_raw.values():
        groups.setdefault((league, m["match_key"]), []).append(m)

    for (league, mk), ms in groups.items():
        base_m = ms[0]
        gst = base_m["game_start"]
        gdt = parse_iso(gst)
        mins_to = (gdt - now).total_seconds() / 60.0 if gdt else -1
        if mins_to < pm_cfg.get("min_minutes_to_start_for_entry", 60) or mins_to > 14 * 24 * 60:
            continue
        home_name, away_name = _split_event_title(base_m["event_title"])
        if not home_name:
            # try from non-draw question
            for m in ms:
                t = _extract_team_from_win_q(m["question"])
                if t:
                    away_or_home = t
            prepped.append(("SKIP_SOCCER", "could not parse teams from " + base_m["event_title"]))
            continue
        div = "E0" if league == "epl" else "SP1"
        pred = soc.predict(home_name, away_name, div)
        if pred is None and league == "ucl":
            for d in ("E0", "SP1", "D1", "I1", "F1"):
                p = soc.predict(home_name, away_name, d)
                if p:
                    pred = p
                    break
        if pred is None:
            for m in ms:
                token_ids.append(m["token_ids"][0])
            prepped.append(("UNRATED_SOCCER", (league, base_m, f"unrated club pair: {home_name} vs {away_name}")))
            continue
        for m in ms:
            q_low = m["question"].lower()
            yes_idx = next((i for i, o in enumerate(m["outcomes"]) if o.lower() == "yes"), 0)
            if "end in a draw" in q_low:
                role, mp = "draw", pred["draw"]
            else:
                tn = _extract_team_from_win_q(m["question"])
                ftn = soc.find_team(tn) if tn else None
                if ftn and ftn == pred["home_team"]:
                    role, mp = "home", pred["home"]
                elif ftn and ftn == pred["away_team"]:
                    role, mp = "away", pred["away"]
                else:
                    continue
            tid = m["token_ids"][yes_idx]
            token_ids.append(tid)
            prepped.append(("READY", (league, mk, m, role, mp, tid, yes_idx, pred, mins_to)))

    # Tennis singles ATP 500+
    age_days = ten.ratings_age_days()
    for m in tennis_raw.values():
        text_all = (m["event_title"] + " " + m["question"] + " " + m["description"]).lower()
        if "doubles" in text_all or "qualifying" in text_all or "qual." in text_all:
            continue
        if not any(k in text_all for k in pm_cfg["atp_premium_keywords"]):
            continue
        gst = m["game_start"]
        gdt = parse_iso(gst) if gst else None
        if gdt:
            mins_to = (gdt - now).total_seconds() / 60.0
            if mins_to < pm_cfg.get("min_minutes_to_start_for_entry", 60) or mins_to > 10 * 24 * 60:
                continue
        else:
            mins_to = 9999
        outs = m["outcomes"]
        if len(outs) != 2:
            continue
        p1_name, p2_name = outs[0], outs[1]
        pid1 = ten.pid_for_name(p1_name)
        pid2 = ten.pid_for_name(p2_name)
        rules = classify_tennis_rules(m["description"])
        mk = m["match_key"]
        if age_days > pm_cfg["tennis_max_ratings_age_days"]:
            token_ids.extend([m["token_ids"][0]])
            prepped.append(("SKIP_TENNIS", (m, f"tennis ratings {age_days}d old (> {pm_cfg['tennis_max_ratings_age_days']}d freshness cap)")))
            continue
        if not pid1 or not pid2:
            token_ids.extend([m["token_ids"][0]])
            prepped.append(("SKIP_TENNIS", (m, f"player name lookup failed ({p1_name}/{p2_name})")))
            continue
        p1 = ten.prob_for(pid1, pid2, surface_from_text(text_all))
        for idx, mp in ((0, p1), (1, 1.0 - p1)):
            tid = m["token_ids"][idx]
            token_ids.append(tid)
            prepped.append(("TENNIS_READY", (m, mk, idx, mp, rules, outs[idx], mins_to)))

    books = get_books(token_ids)
    fair_by_tid = {}
    soccer_tids_groups = []
    for (lg, mk), ms in groups.items():
        g_tids = [str(m["token_ids"][0]) for m in ms]
        if len(g_tids) >= 3:
            soccer_tids_groups.append(g_tids)
    tennis_pairs = {}
    for m in tennis_raw.values():
        tid_list = [str(m["token_ids"][0]), str(m["token_ids"][1])]
        if tid_list[0] in {str(t) for t in token_ids} and tid_list[1] in {str(t) for t in token_ids}:
            tennis_pairs[m["match_key"]] = tid_list
    for g_tids in soccer_tids_groups + list(tennis_pairs.values()):
        fps = group_fair_probs(books, g_tids)
        if fps is not None:
            for tid, fp in zip(g_tids, fps):
                fair_by_tid[tid] = fp

    candidates = []
    skip_notes = []

    for tag, payload in prepped:
        if tag == "UNRATED_SOCCER":
            _, _, reason = payload
            skip_notes.append(reason)
            continue
        if tag == "SKIP_TENNIS":
            m, reason = payload
            skip_notes.append(f"{m['question'][:60]}: {reason}")
            continue
        if tag == "SKIP_SOCCER":
            skip_notes.append(payload)
            continue

        if tag == "READY":
            league, mk, m, role, mp, tid, yes_idx, pred, mins_to = payload
            shares = compute_shares(0.5, pm_cfg)
        else:
            m, mk, idx, mp, rules, pname, mins_to = payload
            league = "atp_premium"
            tid = m["token_ids"][idx]
            yes_idx = idx
            shares = compute_shares(0.5, pm_cfg)
            rules_note = "; ".join(rules["notes"])

        b = books.get(str(tid), {})
        bb, ba = b.get("best_bid"), b.get("best_ask")
        if bb is None or ba is None:
            continue
        tick = m["tick"] or 0.01
        # step 1 tick in front of best bid when spread allows, never crossing best ask
        limit_price = round(min(ba - tick, bb + tick), 4)
        limit_price = round(math.floor((limit_price + 1e-9) / tick) * tick, 4)
        shares = compute_shares(limit_price, pm_cfg)
        stake = round(shares * limit_price, 4)
        mfair = fair_by_tid.get(str(tid), ((bb + ba) / 2.0))
        cand = {
            "league": league, "match_key": mk, "event_id": m.get("event_id", ""), "neg_risk": m.get("neg_risk", False),
            "market_id": m["market_id"],
            "condition_id": m["condition_id"], "token_id": str(tid), "tick": tick,
            "question": m["question"], "outcome": "Yes" if tag == "READY" else m["outcomes"][yes_idx],
            "price": limit_price, "limit_price": limit_price, "shares": shares, "stake": stake,
            "best_ask": ba, "spread": b.get("spread", 999),
            "liquidity": m["liquidity"], "game_start": m["game_start"],
            "minutes_to_start": mins_to, "rules_known": True, "rules_note": "",
        }
        cand.update(signal_fields(mp, mfair, limit_price, pm_cfg))
        if tag == "READY":
            cand["rules_known"] = True
            cand["min_edge"] = 0.06 if (league == "ucl" or m.get("cross_league")) else pm_cfg["min_model_edge"]
        else:
            cand["rules_known"] = rules["known"]
            cand["rules_note"] = rules_note
            cand["min_edge"] = 0.05
        candidates.append(cand)
    return candidates, skip_notes


def scan_pm(conn, cfg, place=True, verbose=False):
    pm_cfg = cfg["polymarket"]
    maintain_pm(conn, cfg)
    halted = storage.is_halted(conn, "pm")
    candidates, skip_notes = build_pm_candidates(conn, cfg)
    rows_open = conn.execute("SELECT * FROM pm_orders WHERE status IN ('OPEN','FILLED')").fetchall()
    books = get_books([c["token_id"] for c in candidates]) if candidates else {}
    port = _pm_portfolio(conn, pm_cfg, books)
    if port["peak_equity"] - port["equity"] >= pm_cfg["max_drawdown_usd"] and not halted:
        storage.set_halted(conn, "pm", "PM max drawdown breached")
        halted = True

    active_token_ids = {r["token_id"] for r in rows_open}
    placed = []
    results = []
    for c in sorted(candidates, key=lambda x: -x["edge"]):
        if c.get("signal_block"):
            c["decision"] = c["signal_block"]
            results.append(c)
            continue
        min_edge = c.get("min_edge", pm_cfg["min_model_edge"])
        edge = c.get("edge", 0.0)
        if edge < min_edge:
            c["decision"] = f"edge {edge:+.3f} < min {min_edge:.3f}"
            results.append(c)
            continue
        if c["token_id"] in active_token_ids or conn.execute(
            "SELECT 1 FROM pm_orders WHERE market_id=? AND status IN ('OPEN','FILLED') LIMIT 1", (c["market_id"],)
        ).fetchone():
            c["decision"] = "already holding/open on this market"
            results.append(c)
            continue
        from .config import stop_file_exists
        d = evaluate_bet(c, port, pm_cfg, halted=halted or stop_file_exists())
        c["decision"] = d.reason if not d.ok else ("placed paper limit" if place else "WOULD PLACE")
        results.append(c)
        if d.ok and place:
            conn.execute(
                """INSERT INTO pm_orders
                   (placed_at, league, match_key, market_id, condition_id, token_id, question, outcome,
                    price, limit_price, shares, stake, model_prob, status, game_start, rules_note)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (utc_iso(), c["league"], c["match_key"], c["market_id"], c["condition_id"], c["token_id"],
                 c["question"], c["outcome"], c["price"], c["limit_price"], c["shares"], c["stake"],
                 c["model_prob"], "OPEN", c["game_start"], c["rules_note"]),
            )
            conn.commit()
            active_token_ids.add(c["token_id"])
            port["open_exposure_total"] += c["stake"]
            port["match_exposure"][c["match_key"]] = port["match_exposure"].get(c["match_key"], 0) + c["stake"]
            placed.append(c)
            storage.log_signal(conn, "pm", c["market_id"], "PLACE_PAPER", "passed model + risk gates", f"px={c['price']} edge={edge}")

    if verbose or place:
        for note in sorted(set(skip_notes))[:8]:
            storage.log_signal(conn, "pm", None, "SKIP_UNIVERSE", note, "")
    return results, port, placed
