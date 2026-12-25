import csv
import io
import math
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from ..config import DATA_DIR
from ..util import get_text

FD_URL = "https://www.football-data.co.uk/mmz4281/{season}/{div}.csv"

TEAM_ALIASES = {
    "brighton hove albion": "brighton",
    "wolverhampton wanderers": "wolves",
    "newcastle united": "newcastle",
    "west ham united": "west ham",
    "nottingham forest": "nottm forest",
    "tottenham hotspur": "tottenham",
    "manchester united": "man united",
    "manchester city": "man city",
    "leeds united": "leeds",
    "athletic club": "ath bilbao",
    "atletico madrid": "ath madrid",
    "real betis": "betis",
    "rayo vallecano": "vallecano",
    "villarreal cf": "villarreal",
    "paris saint germain": "paris sg",
    "psg": "paris sg",
    "bayern munchen": "bayern munich",
    "borussia dortmund": "dortmund",
    "inter milan": "inter",
    "hellas verona": "verona",
    "hull city": "hull",
}


def norm_team(name):
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = s.replace("&", " ").replace("'", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [t for t in s.split() if t not in ("fc", "afc", "cf", "club", "sc", "sad", "the", "cd")]
    s = " ".join(toks)
    return TEAM_ALIASES.get(s, s)


def _parse_date(s):
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s.strip(), fmt).replace(tzinfo=timezone.utc)
        except (ValueError, AttributeError):
            pass
    return None


def load_league_csv(div, seasons=("2324", "2425", "2526", "2627")):
    cache = DATA_DIR / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    rows = []
    now_ts = datetime.now(timezone.utc).timestamp()
    for season in seasons:
        path = cache / f"fd_{div}_{season}.csv"
        text = None
        if path.exists() and now_ts - path.stat().st_mtime < 12 * 3600:
            text = path.read_text(encoding="utf-8")
        else:
            try:
                text = get_text(FD_URL.format(season=season, div=div))
                if "HomeTeam" not in text[:200]:
                    continue
                path.write_text(text, encoding="utf-8")
            except Exception:
                if path.exists():
                    text = path.read_text(encoding="utf-8")
                else:
                    continue
        reader = csv.DictReader(io.StringIO(text))
        for r in reader:
            dt = _parse_date(r.get("Date") or "")
            try:
                hg, ag = int(r["FTHG"]), int(r["FTAG"])
            except (KeyError, ValueError, TypeError):
                continue
            if not dt:
                continue
            rows.append({
                "date": dt, "div": div,
                "home": r["HomeTeam"], "away": r["AwayTeam"],
                "hg": hg, "ag": ag, "res": r.get("FTR"),
            })
    rows.sort(key=lambda x: x["date"])
    return rows


class SoccerPoisson:
    def __init__(self, half_life_days=180.0, prior_games=6.0):
        self.half_life = half_life_days
        self.prior_games = prior_games
        self.leagues = {}
        self.team_index = {}

    def fit(self, div):
        rows = load_league_csv(div)
        if not rows:
            return False
        now = datetime.now(timezone.utc)
        prior = self.prior_games

        def w_of(dt):
            days = max(0.0, (now - dt).total_seconds() / 86400.0)
            return 0.5 ** (days / self.half_life)

        weights = [w_of(r["date"]) for r in rows]
        wsum = sum(weights)
        if wsum <= 0:
            return False
        total_goals = sum(w * (r["hg"] + r["ag"]) for w, r in zip(weights, rows))
        n_w = sum(weights)
        mu = max(0.4, total_goals / (2.0 * n_w))
        home_share = sum(w * r["hg"] for w, r in zip(weights, rows)) / max(1e-6, sum(w * (r["hg"] + r["ag"]) for w, r in zip(weights, rows)))
        ha = home_share / max(1e-6, 1.0 - home_share)

        draw_w = sum(w for w, r in zip(weights, rows) if r["res"] == "D")
        emp_draw = min(0.33, max(0.18, draw_w / wsum))

        gf = {}
        ga = {}
        cnt = {}
        for w, r in zip(weights, rows):
            h, a = r["home"], r["away"]
            gf[h] = gf.get(h, 0.0) + w * r["hg"]
            ga[h] = ga.get(h, 0.0) + w * r["ag"]
            gf[a] = gf.get(a, 0.0) + w * r["ag"]
            ga[a] = ga.get(a, 0.0) + w * r["hg"]
            cnt[h] = cnt.get(h, 0.0) + w
            cnt[a] = cnt.get(a, 0.0) + w

        stats = {}
        for t, n in cnt.items():
            stats[t] = {
                "att": (gf[t] + prior * mu) / ((n + prior) * mu),
                "def": (ga[t] + prior * mu) / ((n + prior) * mu),
                "div": div,
            }
            norm = norm_team(t)
            self.team_index.setdefault(norm, t)
        self.leagues[div] = {"mu": mu, "ha": ha, "emp_draw": emp_draw, "teams": stats}
        return True

    def find_team(self, name):
        norm = norm_team(name)
        if norm in self.team_index:
            return self.team_index[norm]
        # token-subset fallback (e.g. "borussia monchengladbach" vs "mgladbach")
        toks = set(norm.split())
        cands = []
        for tnorm, raw in self.team_index.items():
            tks = set(tnorm.split())
            if toks and (toks.issubset(tks) or tks.issubset(toks)):
                cands.append((len(tks), raw))
        if len(cands) == 1 or (cands and sorted(cands)[-1][0] > sorted(cands)[-2][0]):
            return sorted(cands)[-1][1]
        return None

    def predict(self, home_name, away_name, league_div):
        ht = self.find_team(home_name)
        at = self.find_team(away_name)
        if not ht or not at or ht == at:
            return None
        lg = self.leagues.get(league_div)
        if not lg:
            return None
        h = lg["teams"].get(ht) or next((L["teams"][ht] for L in self.leagues.values() if ht in L["teams"]), None)
        a = lg["teams"].get(at) or next((L["teams"][at] for L in self.leagues.values() if at in L["teams"]), None)
        if not h or not a:
            return None
        mu, ha = lg["mu"], lg["ha"]
        lh = max(0.15, min(4.5, mu * ha * h["att"] * a["def"]))
        la = max(0.15, min(4.5, mu / ha * a["att"] * h["def"]))

        probs = [math.exp(-lh) * lh ** i / math.factorial(i) for i in range(11)]
        qprobs = [math.exp(-la) * la ** j / math.factorial(j) for j in range(11)]
        ph = pd = pa = 0.0
        for i, pi in enumerate(probs):
            for j, pj in enumerate(qprobs):
                p = pi * pj
                if i > j:
                    ph += p
                elif i == j:
                    pd += p
                else:
                    pa += p

        ed = lg["emp_draw"]
        non_draw = ph + pa
        if non_draw > 1e-9:
            ph = ph / non_draw * (1 - ed)
            pa = pa / non_draw * (1 - ed)
        return {"home": ph, "draw": ed, "away": pa, "lh": round(lh, 3), "la": round(la, 3), "home_team": ht, "away_team": at, "cross_league": h["div"] != a["div"]}
