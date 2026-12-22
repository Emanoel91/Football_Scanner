#!/usr/bin/env python3
"""Polymarket football value scanner. Read-only: no keys, no orders.
   pip install requests ; python football_scanner.py
"""
import csv, io, json, math, re, unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import requests
import indicators as ind
from concurrent.futures import ThreadPoolExecutor

GAMMA = "https://gamma-api.polymarket.com"
# football-data.co.uk divisions
MAIN = "E0 E1 E2 E3 EC SC0 SC1 SC2 SC3 D1 D2 I1 I2 SP1 SP2 F1 F2 N1 B1 P1 T1 G1".split()
EXTRA = "ARG AUT BRA CHN DNK FIN IRL JPN MEX NOR POL ROU RUS SWE SWZ USA".split()
SEASONS = ["2425", "2526", "2627"]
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

def parse_date(s):
    return datetime.strptime(s, "%d/%m/%Y" if len(s) == 10 else "%d/%m/%y")

def read_csv(url):
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    return list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig", "ignore"))))

def load_league(code):
    """Returns (full-time rows, half-time rows) as (date, home, away, hg, ag)."""
    base, ft, ht = "https://www.football-data.co.uk/", [], []
    if code in MAIN:
        for season in SEASONS:
            for x in read_csv(f"{base}mmz4281/{season}/{code}.csv"):
                if x.get("FTHG"):
                    key = (parse_date(x["Date"]), x["HomeTeam"], x["AwayTeam"])
                    ft.append((*key, int(x["FTHG"]), int(x["FTAG"])))
                    if x.get("HTHG"):
                        ht.append((*key, int(x["HTHG"]), int(x["HTAG"])))
    else:
        since = datetime.now() - timedelta(days=1100)
        for x in read_csv(f"{base}new/{code}.csv"):
            if x.get("HG") and parse_date(x["Date"]) > since:
                ft.append((parse_date(x["Date"]), x["Home"], x["Away"], int(x["HG"]), int(x["AG"])))
    return ft, ht

def load_models():
    def one(code):
        try:
            ft, ht = load_league(code)
            model = {"ft": fit(ft), "ht": fit(ht) if ht else None, "rows": ft}
            model["xg"] = ind.load_xg(code, match_team, model["ft"]["att"])
            return code, model
        except Exception as ex:
            print(f"{code}: {ex!r}")
            return code, None
    with ThreadPoolExecutor(8) as pool:
        return {c: m for c, m in pool.map(one, MAIN + EXTRA) if m}

def find_league(names, models):
    """Both teams must be found in the same league."""
    best = None
    for code, m in models.items():
        teams = [match_team(n, m["ft"]["att"]) for n in names]
        if all(teams) and teams[0] != teams[1]:
            score = sum(SequenceMatcher(None, norm(n), norm(t)).ratio() for n, t in zip(names, teams))
            if not best or score > best[0]:
                best = (score, code, teams)
    return best[1:] if best else None

def matrix(m, home, away, rho, factor=1.0):
    lh = m["mh"] * m["att"][home] * m["dfn"][away] * factor
    la = m["ma"] * m["att"][away] * m["dfn"][home] / factor
    pois = lambda k, l: math.exp(-l) * l ** k / math.factorial(k)
    out = {}
    for i in range(11):
        for j in range(11):
            tau = {(0, 0): 1 - lh * la * rho, (0, 1): 1 + lh * rho,
                   (1, 0): 1 + la * rho, (1, 1): 1 - rho}.get((i, j), 1)
            out[i, j] = pois(i, lh) * pois(j, la) * tau
    s = sum(out.values())
    return {k: v / s for k, v in out.items()}

def chance(grid, cond):
    return sum(p for (i, j), p in grid.items() if cond(i, j))

def side_of(label, names):
    """0 = home, 1 = away, None = unknown. Works on Polymarket's own names."""
    text = f" {norm(label)} "
    hits = [i for i, n in enumerate(names) if f" {norm(n)} " in text]
    return hits[0] if len(hits) == 1 else None

def price_market(mk, names, ft, ht):
    """(type, label of first outcome, its model probability) or None."""
    kind = (mk.get("sportsMarketType") or "").lower()
    label = mk.get("groupItemTitle") or ""
    text = f"{label} {mk.get('question', '')}"
    outcomes = mk.get("outcomes") or "[]"
    outcomes = json.loads(outcomes) if isinstance(outcomes, str) else outcomes
    if any(w in kind for w in ("corner", "exact", "player", "second_half")):
        return None
    half = "half" in kind
    if kind == "moneyline" or (half and any(w in kind for w in ("result", "moneyline", "winner"))):
        grid = ht if half else ft
        if grid is None:
            return None
        side = side_of(label, names)
        if label.lower().startswith("draw"):
            cond, name = (lambda i, j: i == j), "Draw"
        elif side == 0:
            cond, name = (lambda i, j: i > j), names[0]
        elif side == 1:
            cond, name = (lambda i, j: i < j), names[1]
        else:
            return None
        return ("Half-time" if half else "1X2"), name, chance(grid, cond)
    if half:
        return None
    if "both_teams" in kind or "btts" in kind:
        return "BTTS", "BTTS", chance(ft, lambda i, j: i > 0 and j > 0)
    line = mk.get("line")
    if line is None or abs(float(line) % 1) != 0.5 or len(outcomes) != 2:
        return None
    line = float(line)
    if "spread" in kind:
        side = side_of(outcomes[0], names)
        if side is None:
            return None
        sign = 1 if side == 0 else -1
        return "Spread", f"{outcomes[0]} {line:+}", chance(ft, lambda i, j: sign * (i - j) + line > 0)
    if "total" in kind and outcomes[0].lower() == "over":
        if "team" in kind:
            side = side_of(text, names)
            if side is None:
                return None
            return "Team total", f"{names[side]} over {abs(line)}", chance(ft, lambda i, j: (i, j)[side] > abs(line))
        return "Total", f"Over {line}", chance(ft, lambda i, j: i + j > line)
    return None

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

def fetch_events():
    events, now = [], datetime.now(timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    for offset in range(0, 5000, 100):
        try:
            page = get("/events", tag_slug="soccer", closed="false", limit=100, offset=offset,
                       end_date_min=now.strftime(fmt),
                       end_date_max=(now + timedelta(days=DAYS_AHEAD + 1)).strftime(fmt))
        except Exception:
            if not events:
                raise
            print("Event list is incomplete.")
            break
        events += page
        if len(page) < 100:
            break
    return events

def scan(models, events, weights=ind.WEIGHTS):
    """Returns (matches, bets, unmatched titles)."""
    games = {}
    for e in events:
        title = re.split(r" - ", e.get("title", ""))[0]
        if len(re.split(r"\s+vs\.?\s+", title)) == 2:
            games.setdefault(title, []).append(e)
    matches, bets, unmatched = [], [], []
    now, values = datetime.now(timezone.utc), ind.load_values()
    for title, group in games.items():
        names = re.split(r"\s+vs\.?\s+", title)
        excluded = re.search(r"\b(W|WFC|Women|Femenino|U\d\d|II)\b", title)
        found = None if excluded else find_league(names, models)
        if not found:
            unmatched.append(title)
            continue
        code, (h, a) = found
        model = models[code]
        if min(model["ft"]["games"][h], model["ft"]["games"][a]) < MIN_GAMES:
            unmatched.append(title)
            continue
        factor, info = ind.analyse(model, code, h, a, values, weights)
        ft = matrix(model["ft"], h, a, RHO, factor)
        ht = matrix(model["ht"], h, a, 0, factor) if model["ht"] and h in model["ht"]["att"] and a in model["ht"]["att"] else None
        row = {"info": info, "match": title, "league": code, "data teams": f"{h} / {a}", "start": None,
               "url": "https://polymarket.com/event/" + min((e["slug"] for e in group), key=len)}
        for e in group:
            for mk in e.get("markets", []):
                start = parse_time(mk.get("gameStartTime") or e.get("startTime"))
                bid, ask = mk.get("bestBid"), mk.get("bestAsk")
                if mk.get("closed") or not start or not now < start < now + timedelta(days=DAYS_AHEAD):
                    continue
                priced = price_market(mk, names, ft, ht)
                if not priced:
                    continue
                kind, label, q = priced
                row["start"] = start
                if kind == "1X2" and ask:
                    key = "draw" if label == "Draw" else "home" if label == names[0] else "away"
                    row[f"{key} price"], row[f"{key} model"] = float(ask), q
                if not bid or not ask:
                    continue
                rate = (mk.get("feeSchedule") or {}).get("rate", 0.05) if mk.get("feesEnabled") else 0
                # buying the second outcome (NO / Under / other team) costs 1 - best bid
                for first, price, p in ((True, float(ask), q), (False, 1 - float(bid), 1 - q)):
                    cost = price + rate * price * (1 - price)
                    if not 0.15 <= price <= 0.85:
                        continue
                    if kind in ("1X2", "Half-time", "BTTS"):
                        bet = f"{'YES' if first else 'NO'}: {label}"
                    elif first:
                        bet = label
                    elif kind == "Spread":
                        outcomes = mk["outcomes"]
                        outcomes = json.loads(outcomes) if isinstance(outcomes, str) else outcomes
                        bet = f"{outcomes[1]} {-float(mk['line']):+}"
                    else:
                        bet = label.replace("over", "under").replace("Over", "Under")
                    bets.append({"match": title, "league": code, "start": start, "type": kind,
                                 "bet": bet, "price": price, "model": p, "edge": p - cost,
                                 "spread": float(ask) - float(bid),
                                 "stake": min(max(p - cost, 0) / (1 - cost) / 4, 0.03),
                                 "url": "https://polymarket.com/event/" + e["slug"]})
        if row["start"]:
            matches.append(row)
    return matches, bets, unmatched

def main():
    matches, bets, unmatched = scan(load_models(), fetch_events())
    picks = sorted((b for b in bets if b["edge"] >= MIN_EDGE and b["spread"] <= MAX_SPREAD), key=lambda b: -b["edge"])
    seen = set()
    for b in picks:
        if b["match"] not in seen:
            seen.add(b["match"])
            print(f"{b['match']} | {b['bet']} @ {b['price']:.2f} | edge {b['edge']:.1%} | {b['url']}")
    print(f"{len(matches)} matches compared, {len(unmatched)} without data, {len(seen)} with value.")

if __name__ == "__main__":
    main()
