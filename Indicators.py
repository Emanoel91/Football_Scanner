"""Extra indicators: table rank, form, home/away, H2H, squad value, xG, season strength."""
import csv, math, os
from datetime import datetime
import requests

UNDERSTAT = {"E0": "EPL", "SP1": "La_liga", "D1": "Bundesliga", "I1": "Serie_A", "F1": "Ligue_1"}
SEASON_START = datetime(2026, 7, 1)
CALENDAR = set("ARG BRA CHN FIN IRL JPN NOR SWE USA".split())  # season = calendar year
# Hand-picked, NOT backtested. 0 switches an indicator off.
WEIGHTS = {"rank": .03, "form": .08, "venue": .06, "h2h": .03, "value": .08, "xg": .08, "season": .03}

def load_xg(code, match_team, teams):
    """team -> xG difference per game; {} if Understat is unavailable."""
    if code not in UNDERSTAT:
        return {}
    try:
        r = requests.get(f"https://understat.com/getLeagueData/{UNDERSTAT[code]}/2026", timeout=15,
                         headers={"X-Requested-With": "XMLHttpRequest", "User-Agent": "Mozilla/5.0",
                                  "Referer": "https://understat.com/"})
        r.raise_for_status()
        out = {}
        for t in r.json()["teams"].values():
            name, games = match_team(t["title"], teams), t["history"]
            if name and games:
                out[name] = sum(float(g["xG"]) - float(g["xGA"]) for g in games) / len(games)
        return out
    except Exception as ex:
        print(f"xG {code}: {ex!r}")
        return {}

def load_values(path="squad_values.csv"):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8-sig") as f:
        return {x["team"].strip(): float(x["value_eur_m"]) for x in csv.DictReader(f) if x.get("value_eur_m")}

def points(gf, ga):
    return 3 if gf > ga else 1 if gf == ga else 0

def games_of(rows, team, venue=None):
    """(date, opponent, goals for, goals against, 'H'/'A'), oldest first."""
    out = []
    for d, h, a, hg, ag in sorted(rows):
        if h == team and venue in (None, "H"):
            out.append((d, a, hg, ag, "H"))
        elif a == team and venue in (None, "A"):
            out.append((d, h, ag, hg, "A"))
    return out

def ppg(games):
    return sum(points(g[2], g[3]) for g in games) / len(games) if games else None

def diff(x, y, scale=1.0):
    return 0.0 if x is None or y is None else (x - y) / scale

def analyse(model, code, home, away, values, weights):
    """Returns (goal factor for the home side, info dict)."""
    rows = model["rows"]
    start = datetime(2026, 1, 1) if code in CALENDAR else SEASON_START
    season = [r for r in rows if r[0] >= start]
    teams = {t for r in season for t in r[1:3]}
    def key(t):
        g = games_of(season, t)
        gd = sum(x[2] - x[3] for x in g)
        return (sum(points(x[2], x[3]) for x in g), gd, sum(x[2] for x in g))
    table = sorted(teams, key=key, reverse=True)
    rank = {t: i + 1 for i, t in enumerate(table)}
    gdpg = {t: key(t)[1] / len(games_of(season, t)) for t in (home, away) if t in teams}
    form = {t: games_of(rows, t)[-5:] for t in (home, away)}
    venue_h, venue_a = games_of(season, home, "H"), games_of(season, away, "A")
    h2h = [g for g in games_of(rows, home) if g[1] == away][-6:]
    h2h_edge = (ppg(h2h) - ppg([(0, 0, g[3], g[2]) for g in h2h])) / 3 * len(h2h) / (len(h2h) + 4) if h2h else 0
    vh, va = values.get(home), values.get(away)
    xh, xa = model["xg"].get(home), model["xg"].get(away)
    signals = {
        "rank": diff(rank.get(away), rank.get(home), len(table) or 1),
        "form": diff(ppg(form[home]), ppg(form[away]), 3),
        "venue": diff(ppg(venue_h), ppg(venue_a), 3),
        "h2h": h2h_edge,
        "value": math.log(vh / va) if vh and va else 0.0,
        "xg": diff(xh, xa),
        "season": diff(gdpg.get(home), gdpg.get(away)),
    }
    z = sum(weights[k] * v for k, v in signals.items())
    factor = math.exp(max(-0.2, min(0.2, z)))
    letters = lambda t: "".join("W" if g[2] > g[3] else "D" if g[2] == g[3] else "L" for g in form[t])
    info = {"rank": f"{rank.get(home, '?')} - {rank.get(away, '?')}",
            "form": f"{letters(home)} - {letters(away)}",
            "xGD/game": f"{xh:+.2f} / {xa:+.2f}" if xh is not None and xa is not None else "n/a",
            "value €m": f"{vh:.0f} / {va:.0f}" if vh and va else "n/a",
            "home adj %": (factor - 1) * 100,
            "signals": {k: weights[k] * v * 100 for k, v in signals.items()},
            "recent": [{"team": t, "date": g[0].date(), "venue": g[4], "opponent": g[1], "score": f"{g[2]}-{g[3]}"}
                       for t in (home, away) for g in reversed(form[t])],
            "h2h": [{"date": g[0].date(), "home side": home if g[4] == "H" else away,
                     "score (today's home - away)": f"{g[2]}-{g[3]}"} for g in reversed(h2h)]}
    return factor, info
