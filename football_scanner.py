#!/usr/bin/env python3
"""Polymarket football value scanner. Read-only: no keys, no orders.
   pip install requests ; python football_scanner.py
"""
import csv, io, json, math, re, unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import requests

GAMMA = "https://gamma-api.polymarket.com"
# Polymarket sport code -> football-data.co.uk division (check with /sports)
LEAGUES = {"epl": "E0", "lal": "SP1", "bun": "D1", "sea": "I1", "fl1": "F1"}
SEASONS = ["2526", "2627"]
DAYS_AHEAD = 7
MIN_EDGE = 0.05      # model probability minus total cost
MAX_EDGE = 0.15      # above this: usually missing news or model error
MAX_SPREAD = 0.04
MIN_GAMES = 12
HALF_LIFE = 180      # days
RHO = -0.08          # Dixon-Coles low-score correction
ALIASES = {  # normalized Polymarket name -> normalized football-data name
    "manchester united": "man united", "manchester city": "man city",
    "nottingham forest": "nottm forest", "wolverhampton wanderers": "wolves",
    "atletico de madrid": "ath madrid", "atletico madrid": "ath madrid",
    "athletic": "ath bilbao", "athletic bilbao": "ath bilbao",
    "real betis balompie": "betis", "real sociedad de futbol": "sociedad",
    "rayo vallecano de madrid": "vallecano", "celta de vigo": "celta",
    "borussia monchengladbach": "mgladbach", "eintracht frankfurt": "ein frankfurt",
    "bayer 04 leverkusen": "leverkusen", "internazionale milano": "inter",
    "paris saint germain": "paris sg",
}

def norm(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\b(fc|afc|cf|sc|ssc|as|ac|cd|ud|rc|rcd|sv|vfb|vfl|tsg|club|calcio|1|04|05|1846|1899|1901|1909|1910)\b", " ", s)
    return " ".join(s.split())

def match_team(name, teams):
    n = norm(name)
    n = ALIASES.get(n, n)
    def score(t):
        a = norm(t)
        if a == n:
            return 2.0
        sub = bool(re.search(rf"\b{re.escape(a)}\b", n))
        return SequenceMatcher(None, a, n).ratio() + (0.3 if sub else 0)
    best = max(teams, key=score)
    return best if score(best) >= 0.8 else None

def load_results(div):
    rows = []
    for season in SEASONS:
        url = f"https://www.football-data.co.uk/mmz4281/{season}/{div}.csv"
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        for x in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig", "ignore"))):
            if not x.get("FTHG"):
                continue
            fmt = "%d/%m/%Y" if len(x["Date"]) == 10 else "%d/%m/%y"
            d = datetime.strptime(x["Date"], fmt)
            rows.append((d, x["HomeTeam"], x["AwayTeam"], int(x["FTHG"]), int(x["FTAG"])))
    return rows

def fit(rows):
    """Time-weighted Poisson attack/defence ratings."""
    now = datetime.now()
    data = [(0.5 ** ((now - d).days / HALF_LIFE), h, a, hg, ag) for d, h, a, hg, ag in rows]
    teams = {t for r in data for t in r[1:3]}
    total = sum(w for w, *_ in data)
    mh = sum(w * hg for w, _, _, hg, _ in data) / total
    ma = sum(w * ag for w, _, _, _, ag in data) / total
    att, dfn = dict.fromkeys(teams, 1.0), dict.fromkeys(teams, 1.0)
    prior = 3.0  # shrink toward an average team
    for _ in range(50):
        num, den = dict.fromkeys(teams, prior), dict.fromkeys(teams, prior)
        for w, h, a, hg, ag in data:
            num[h] += w * hg; den[h] += w * mh * dfn[a]
            num[a] += w * ag; den[a] += w * ma * dfn[h]
        att = {t: num[t] / den[t] for t in teams}
        num, den = dict.fromkeys(teams, prior), dict.fromkeys(teams, prior)
        for w, h, a, hg, ag in data:
            num[a] += w * hg; den[a] += w * mh * att[h]
            num[h] += w * ag; den[h] += w * ma * att[a]
        dfn = {t: num[t] / den[t] for t in teams}
    games = {t: sum(t in r[1:3] for r in data) for t in teams}
    return {"att": att, "dfn": dfn, "mh": mh, "ma": ma, "games": games}

def probs(m, home, away):
    lh = m["mh"] * m["att"][home] * m["dfn"][away]
    la = m["ma"] * m["att"][away] * m["dfn"][home]
    pois = lambda k, l: math.exp(-l) * l ** k / math.factorial(k)
    out = {"home": 0.0, "draw": 0.0, "away": 0.0}
    for i in range(11):
        for j in range(11):
            p = pois(i, lh) * pois(j, la)
            tau = {(0, 0): 1 - lh * la * RHO, (0, 1): 1 + lh * RHO,
                   (1, 0): 1 + la * RHO, (1, 1): 1 - RHO}.get((i, j), 1)
            out["home" if i > j else "draw" if i == j else "away"] += p * tau
    s = sum(out.values())
    return {k: v / s for k, v in out.items()}

def get(path, **params):
    r = requests.get(GAMMA + path, params=params, timeout=30)
    r.raise_for_status()
    return r.json()

def parse_time(s):
    if not s:
        return None
    s = s.replace(" ", "T").replace("Z", "+00:00")
    if re.search(r"[+-]\d\d$", s):
        s += ":00"
    return datetime.fromisoformat(s)

def evaluate(event, model):
    title = re.split(r" - |: ", event.get("title", ""))[0]
    parts = re.split(r"\s+vs\.?\s+", title)
    if len(parts) != 2:
        return []
    markets = [x for x in event.get("markets", [])
               if x.get("sportsMarketType") == "moneyline" and not x.get("closed")]
    if not markets:
        return []
    home, away = (match_team(p, model["att"]) for p in parts)
    if not home or not away or min(model["games"][home], model["games"][away]) < MIN_GAMES:
        print(f"  skipped (name/data): {title}")
        return []
    p = probs(model, home, away)
    now, picks = datetime.now(timezone.utc), []
    for mk in markets:
        start = parse_time(mk.get("gameStartTime") or event.get("startTime"))
        if not start or not now < start < now + timedelta(days=DAYS_AHEAD):
            continue
        label = mk.get("groupItemTitle") or ""
        if label.lower().startswith("draw"):
            side = "draw"
        else:
            team = match_team(label, model["att"]) if label else None
            side = "home" if team == home else "away" if team == away else None
        bid, ask = mk.get("bestBid"), mk.get("bestAsk")
        if not side or not bid or not ask or ask - bid > MAX_SPREAD:
            continue
        rate = (mk.get("feeSchedule") or {}).get("rate", 0.05) if mk.get("feesEnabled") else 0
        # buying NO costs 1 - best YES bid
        for bet, price, q in (("YES", float(ask), p[side]), ("NO", 1 - float(bid), 1 - p[side])):
            cost = price + rate * price * (1 - price)
            edge = q - cost
            if edge >= MIN_EDGE and 0.15 <= price <= 0.85:
                kelly = edge / (1 - cost) / 4  # quarter Kelly
                picks.append({"edge": edge, "match": title, "start": start,
                              "bet": f"{bet} on {label}", "price": price, "model": q, "spread": float(ask) - float(bid),
                              "stake": min(kelly, 0.03), "url": "https://polymarket.com/event/" + event["slug"]})
    return picks

def main():
    sports = {s["sport"]: s for s in get("/sports")}
    picks = []
    for code, div in LEAGUES.items():
        if code not in sports:
            print(f"{code}: not found. Available: {sorted(sports)}")
            continue
        print(f"Scanning {code}...")
        try:
            model = fit(load_results(div))
            events, offset = [], 0
            while True:
                page = get("/events", series_id=sports[code]["series"], closed="false",
                           limit=100, offset=offset)
                events += page
                offset += len(page)
                if len(page) < 100:
                    break
            for e in events:
                picks += evaluate(e, model)
        except Exception as ex:
            print(f"  error: {ex}")
    if not picks:
        print("\nNo value bet found. Doing nothing is a valid result.")
        return
    seen = set()
    for x in sorted(picks, key=lambda x: -x["edge"]):
        if x["match"] in seen:  # one bet per match
            continue
        seen.add(x["match"])
        flag = "  [CHECK NEWS: edge unusually large]" if x["edge"] > MAX_EDGE else ""
        print(f"\n{x['match']}  ({x['start']:%Y-%m-%d %H:%M} UTC){flag}\n"
              f"  {x['bet']}: price {x['price']:.2f} | model {x['model']:.2f} | edge {x['edge']:.1%}\n"
              f"  max stake {x['stake']:.1%} of bankroll\n  {x['url']}")

if __name__ == "__main__":
    main()
