import json
import urllib.request
from datetime import timedelta

from ..util import get_json, parse_iso, utc_now

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"


def _jloads(val, default):
    if isinstance(val, list):
        return val
    if isinstance(val, str) and val:
        try:
            return json.loads(val)
        except ValueError:
            return default
    return default


def _norm_market(m, parent_event=None):
    outcomes = _jloads(m.get("outcomes"), [])
    token_ids = _jloads(m.get("clobTokenIds"), [])
    prices = _jloads(m.get("outcomePrices"), [])
    if len(token_ids) < 2:
        return None
    pe = parent_event or {}
    game_start = m.get("gameStartTime") or m.get("game_start_time")
    gs_dt = parse_iso(game_start)
    ev_id = str(pe.get("id") or m.get("eventId") or "")
    neg = m.get("negRiskMarketID") or m.get("neg_risk_market_id") or ""
    match_key = str(neg) if neg else (ev_id or f"{m.get('question')}|{game_start}")
    try:
        liq = float(m.get("liquidityClob") or m.get("liquidity") or 0)
    except (TypeError, ValueError):
        liq = 0.0
    try:
        min_sz = float(m.get("orderMinSize") or 5)
    except (TypeError, ValueError):
        min_sz = 5.0
    try:
        tick = float(m.get("orderPriceMinTickSize") or 0.01)
    except (TypeError, ValueError):
        tick = 0.01
    return {
        "market_id": str(m.get("id") or ""),
        "condition_id": m.get("conditionId") or m.get("condition_id"),
        "question": m.get("question") or "",
        "sports_market_type": m.get("sportsMarketType"),
        "event_id": ev_id,
        "event_title": pe.get("title") or m.get("eventTitle") or "",
        "match_key": match_key,
        "game_start": gs_dt.isoformat() if gs_dt else None,
        "outcomes": outcomes,
        "token_ids": token_ids,
        "outcome_prices": [float(p) for p in prices if p is not None],
        "liquidity": liq,
        "min_shares": min_sz,
        "tick": tick,
        "neg_risk": bool(m.get("negRisk")),
        "active": bool(m.get("active", True)) and not bool(m.get("closed")),
        "accepting_orders": bool(m.get("acceptingOrders", True)),
        "description": m.get("description") or "",
    }


def fetch_series_moneylines(series_id, max_pages=3):
    out = {}
    for page in range(max_pages):
        evs = get_json(f"{GAMMA}/events", params={
            "series_id": series_id, "active": "true", "closed": "false",
            "limit": 50, "offset": 50 * page,
        })
        if not evs:
            break
        for ev in evs:
            for m in ev.get("markets", []):
                if m.get("sportsMarketType") != "moneyline":
                    continue
                nm = _norm_market(m, ev)
                if nm and nm["active"] and nm["accepting_orders"] and nm["game_start"]:
                    out[nm["condition_id"]] = nm
        if len(evs) < 50:
            break
    return list(out.values())


def fetch_tag_moneylines(tag_id, limit=100):
    ms = get_json(f"{GAMMA}/markets", params={
        "tag_id": tag_id, "active": "true", "closed": "false", "limit": limit,
    })
    out = {}
    for m in ms:
        if m.get("sportsMarketType") != "moneyline":
            continue
        nm = _norm_market(m, None)
        if nm and nm["active"] and nm["accepting_orders"]:
            out[nm["condition_id"]] = nm
    return list(out.values())


def get_books(token_ids):
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import quote
    from ..util import http_bytes

    ids = [str(t) for t in dict.fromkeys(token_ids) if t]
    books = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        payload = json.dumps([{"token_id": t} for t in chunk]).encode()
        req = urllib.request.Request(
            f"{CLOB}/books", data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "auto-trader/0.1"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                rows = json.loads(resp.read().decode())
        except Exception:
            def _one(tid):
                raw = http_bytes(f"{CLOB}/book?token_id={quote(tid)}", timeout=5, retries=0)
                return json.loads(raw.decode())

            rows = []
            with ThreadPoolExecutor(max_workers=10) as ex:
                for fut in [ex.submit(_one, t) for t in chunk]:
                    try:
                        rows.append(fut.result(timeout=12))
                    except Exception:
                        pass
        for b in rows:
            bids = [float(x["price"]) for x in b.get("bids", []) if x.get("price") is not None]
            asks = [float(x["price"]) for x in b.get("asks", []) if x.get("price") is not None]
            bb = max(bids) if bids else None
            ba = min(asks) if asks else None
            books[str(b.get("asset_id"))] = {
                "best_bid": bb,
                "best_ask": ba,
                "spread": (ba - bb) if (bb is not None and ba is not None) else 999.0,
                "tick": float(b.get("tick_size") or 0.01),
            }
    return books


def get_market_by_id(market_id):
    return get_json(f"{GAMMA}/markets/{market_id}")
