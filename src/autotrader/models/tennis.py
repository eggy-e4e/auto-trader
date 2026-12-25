import csv
import re
import unicodedata
import zlib
from pathlib import Path


def norm_name(name):
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = "".join(ch.lower() if ch.isalpha() else " " for ch in s)
    return " ".join(s.split())


def elo_expected(ra, rb):
    return 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))


def parse_hf_name(hf_name):
    parts = (hf_name or "").strip().split()
    if not parts:
        return "", ""
    i = 0
    while i < len(parts) - 1 and not re.fullmatch(r"[A-Za-z]\.([A-Za-z]\.)*", parts[i]):
        i += 1
    surname = norm_name(" ".join(parts[:i])) if i > 0 else ""
    ini = parts[i][0].lower() if i < len(parts) else ""
    return surname, ini


def _clean_match_row(r):
    lvl = r.get("tourney_level") or ""
    score = (r.get("score") or "").upper()
    tname = (r.get("tourney_name") or "").lower()
    if any(x in score for x in ("RET", "W/O", "WO ", "ABD", "DEF")) or not r.get("score"):
        return None
    if "next gen" in tname or "exhibition" in tname:
        return None
    dt_s = r.get("tourney_date") or "0"
    ts = r.get("start_time_utc") or ""
    if len(ts) >= 10 and ts[4] == "-" and ts[7] == "-":
        match_day = ts[:10].replace("-", "")
        # guard against timezone boundary mismatch: keep within 1 day of tourney_date
        if match_day[:6] == dt_s[:6]:
            dt_s = match_day
    return lvl, dt_s, (r.get("surface") or "Hard")


class TennisElo:
    def __init__(self, k=32.0):
        self.k = k
        self.base = {}
        self.surf = {}
        self.name_counts = {}
        self.recent_name_pid = {}
        self.as_of_date = None
        self.matches_used = 0

    def pid_for_name(self, name):
        n = norm_name(name)
        if "," in (name or ""):
            parts = (name or "").split(",", 1)
            n = norm_name(parts[1] + " " + parts[0])
        if n in self.recent_name_pid:
            return self.recent_name_pid[n]
        toks = n.split()
        if len(toks) >= 2:
            key = (toks[0][0], toks[-1])
            if key in self.by_last_initial:
                return self.by_last_initial[key]
        return None

    def train_from_dir(self, csv_dir, years=range(2021, 2027), levels=("G", "M", "A", "F"), surface_blend=0.0, hf_2026_csv=None):
        self.by_last_initial = {}
        base = {}
        surf = {}
        last_name_pid = {}
        last_initial_pid = {}
        rows = []
        lookup_full = {}
        lookup_tok = {}
        sack_2026_max = ""
        for y in years:
            p = Path(csv_dir) / f"atp_matches_{y}.csv"
            if not p.exists():
                continue
            with p.open(encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    cleaned = _clean_match_row(r)
                    if not cleaned:
                        continue
                    lvl, date_s, surface = cleaned
                    if levels and lvl not in levels:
                        continue
                    try:
                        wid, lid = int(r["winner_id"]), int(r["loser_id"])
                    except (KeyError, ValueError):
                        continue
                    wname, lname = r.get("winner_name") or "", r.get("loser_name") or ""
                    rows.append((date_s, wid, lid, wname, lname, surface))
                    if str(y) == "2026":
                        sack_2026_max = max(sack_2026_max, date_s)
                    for nm, pid in ((wname, wid), (lname, lid)):
                        toks = norm_name(nm).split()
                        if len(toks) >= 2:
                            lookup_full.setdefault((toks[0][0], " ".join(toks[1:])), set()).add(pid)
                            lookup_tok.setdefault((toks[0][0], toks[-1]), set()).add(pid)

        hf_used = 0
        if hf_2026_csv and Path(hf_2026_csv).exists():
            def resolve_hf(hn):
                sur, ini = parse_hf_name(hn)
                if not sur or not ini:
                    return None, sur, ini
                for table, key in ((lookup_full, (ini, sur)), (lookup_tok, (ini, sur.split()[-1]))):
                    cands = table.get(key) or set()
                    if len(cands) == 1:
                        return next(iter(cands)), sur, ini
                return -(zlib.crc32(f"{ini}:{sur}".encode()) % 50_000_000 + 1), sur, ini

            with Path(hf_2026_csv).open(encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    cleaned = _clean_match_row(r)
                    if not cleaned:
                        continue
                    lvl, date_s, surface = cleaned
                    if date_s <= sack_2026_max:
                        continue
                    if levels and lvl not in levels:
                        continue
                    wid, wsur, wini = resolve_hf(r.get("winner_name"))
                    lid, lsur, lini = resolve_hf(r.get("loser_name"))
                    rows.append((date_s, wid, lid, r.get("winner_name") or "", r.get("loser_name") or "", surface))
                    for ini, sur, pid in ((wini, wsur, wid), (lini, lsur, lid)):
                        if ini and sur and len(sur.split()[-1]) > 1:
                            last_initial_pid.setdefault((ini, sur.split()[-1]), pid)
                    hf_used += 1

        rows.sort(key=lambda x: x[0])

        for date_s, wid, lid, wname, lname, surface in rows:
            ra = base.get(wid, 1500.0)
            rb = base.get(lid, 1500.0)
            ea = elo_expected(ra, rb)
            base[wid] = ra + self.k * (1.0 - ea)
            base[lid] = rb - self.k * ea

            sa = surf.get((wid, surface), 1500.0)
            sb = surf.get((lid, surface), 1500.0)
            sea = elo_expected(sa, sb)
            surf[(wid, surface)] = sa + self.k * (1.0 - sea)
            surf[(lid, surface)] = sb - self.k * sea

            for nm, pid in ((wname, wid), (lname, lid)):
                n = norm_name(nm)
                last_name_pid[n] = pid
                toks = n.split()
                if len(toks) >= 2 and len(toks[-1]) > 1:
                    last_initial_pid[(toks[0][0], toks[-1])] = pid
            self.as_of_date = max(self.as_of_date or "", date_s)

        self.base = base
        self.surf = surf
        self.recent_name_pid = last_name_pid
        self.by_last_initial = last_initial_pid
        self.surface_blend = surface_blend
        self.matches_used = len(rows)
        self.hf_matches_used = hf_used
        return self

    def prob_for(self, pid_a, pid_b, surface="Hard"):
        pb = elo_expected(self.base.get(pid_a, 1500.0), self.base.get(pid_b, 1500.0))
        ps = elo_expected(self.surf.get((pid_a, surface), 1500.0), self.surf.get((pid_b, surface), 1500.0))
        w = getattr(self, "surface_blend", 0.0)
        return (1.0 - w) * pb + w * ps

    def ratings_age_days(self):
        from datetime import datetime, timezone
        if not self.as_of_date or len(self.as_of_date) < 8:
            return 9999
        d = datetime.strptime(self.as_of_date[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - d).days


def surface_from_text(text):
    t = (text or "").lower()
    if "clay" in t or "roland garros" in t or "monte" in t or "madrid" in t or "rome" in t or "barcelona" in t or "hamburg" in t:
        return "Clay"
    if "grass" in t or "wimbledon" in t or "queen" in t or "halle" in t:
        return "Grass"
    return "Hard"
