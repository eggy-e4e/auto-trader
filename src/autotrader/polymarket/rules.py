import re


def classify_tennis_rules(description):
    text = (description or "").lower()
    out = {
        "known": False,
        "retirement_advancer": False,
        "walkover_mode": None,
        "deadline_days": None,
        "notes": [],
    }
    if not text.strip():
        out["notes"].append("empty description")
        return out

    if "player who advances" in text or ("retirement" in text and "advances" in text):
        out["retirement_advancer"] = True
        out["notes"].append("mid-match retirement pays advancer 1.0; retiring holder gets 0 (no refund)")

    m = re.search(r"winner has not been determined by ([a-z]+ \d+, \d{4}).{0,40}\((\d+) days after", text)
    if m:
        out["deadline_days"] = int(m.group(2))

    if "walkover" in text:
        # inspect the walkover sentence(s) specifically
        for sent in re.split(r"(?<=[.!?])\s+", text):
            if "walkover" in sent:
                if "50-50" in sent or "50/50" in sent:
                    out["walkover_mode"] = "50_50"
                elif "last fair market price" in sent or "lfmp" in sent:
                    out["walkover_mode"] = "lfmp"
                else:
                    out["walkover_mode"] = "other"
    elif "last fair market price" in text:
        out["walkover_mode"] = "lfmp"

    if "walkover_mode" in out and out["walkover_mode"] in ("50_50", "lfmp") and out["retirement_advancer"]:
        out["known"] = True
    elif out["retirement_advancer"] and ("walkover" not in text):
        # rules specify retirement but omit pre-match walkover wording -> incomplete
        out["notes"].append("missing explicit walkover clause")
    if out["walkover_mode"] == "50_50":
        out["notes"].append("pre-match walkover resolves 50-50 ($0.50/share), not refund at cost")
    elif out["walkover_mode"] == "lfmp":
        out["notes"].append("walkover resolves at last fair market price")
    return out
