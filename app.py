"""Single-page Streamlit dashboard for the football value scanner (read-only)."""
import pandas as pd
import streamlit as st
import football_scanner as s
import indicators as ind

st.set_page_config(page_title="Football Value Scanner", page_icon="⚽", layout="wide")
s.DAYS_AHEAD = 14  # fetch window; narrowed by the filter below
MODEL_VERSION = 2
TYPES = ["1X2", "Spread", "Total", "Half-time", "BTTS", "Team total"]

@st.cache_resource(ttl=6 * 3600, show_spinner="Loading league data...")
def models(version):  # bump MODEL_VERSION when the model structure changes
    return s.load_models()

@st.cache_data(ttl=120, show_spinner="Scanning Polymarket...")
def scan(weights):
    return s.scan(models(MODEL_VERSION), s.fetch_events(), dict(weights))

st.title("⚽ Football Value Scanner")
c = st.columns(4)
days = c[0].slider("Days ahead", 1, 14, 7)
min_edge = c[1].slider("Min edge (%)", 0, 20, 5) / 100
max_spread = c[2].slider("Max spread (¢)", 1, 15, 4) / 100
bankroll = c[3].number_input("Bankroll ($)", min_value=0.0, value=100.0, step=50.0)
c = st.columns([3, 3, 1])
types = c[0].multiselect("Market types", TYPES, TYPES)
league_box = c[1].empty()
only_value = c[2].checkbox("Value only")
if c[2].button("Refresh"):
    st.cache_data.clear()
    st.cache_resource.clear()

with st.expander("Indicator weights (0 = off, not backtested)"):
    cols = st.columns(len(ind.WEIGHTS))
    weights = tuple((k, col.slider(k, 0.0, 0.2, v, 0.01)) for col, (k, v) in zip(cols, ind.WEIGHTS.items()))

try:
    matches, bets, unmatched = scan(weights)
except Exception as ex:
    st.error(f"Scan failed: {ex!r}")
    st.stop()
if not matches:
    st.info("No comparable matches found.")
    st.stop()

leagues = sorted({m["league"] for m in matches})
chosen = league_box.multiselect("Leagues (empty = all)", leagues) or leagues
end = pd.Timestamp.now(tz="UTC") + pd.Timedelta(days=days)
keep = lambda x: x["league"] in chosen and x["start"] <= end
good = sorted((b for b in bets if keep(b) and b["type"] in types and b["edge"] >= min_edge
               and b["spread"] <= max_spread + 1e-9), key=lambda b: -b["edge"])
best = {}
for b in good:
    best.setdefault(b["match"], b)

rows = []
for m in filter(keep, matches):
    b = best.get(m["match"])
    if only_value and not b:
        continue
    rows.append({"start": m["start"], "league": m["league"], "match": m["match"],
                 **{f"{k} {v}": m.get(f"{k} {v}") for v in ("price", "model") for k in ("home", "draw", "away")},
                 "best bet": f"{b['type']} · {b['bet']}" if b else "—",
                 "at": b["price"] if b else None, "edge": b["edge"] if b else None,
                 "max stake $": b["stake"] * bankroll if b else None,
                 **{k: m["info"][k] for k in ("rank", "form", "xGD/game", "value €m", "home adj %")},
                 "data teams": m["data teams"], "url": b["url"] if b else m["url"]})

def show(data):
    df = pd.DataFrame(data)
    cfg = {"start": st.column_config.DatetimeColumn("start (UTC)", format="MM-DD HH:mm"),
           "url": st.column_config.LinkColumn("market", display_text="open")}
    for col in df.columns:
        if col.endswith("model") or col == "edge":
            df[col] = df[col] * 100
            cfg[col] = st.column_config.NumberColumn(col + " %", format="%.1f")
        elif col.endswith("price") or col in ("at", "spread", "max stake $"):
            cfg[col] = st.column_config.NumberColumn(format="%.2f")
    st.dataframe(df, hide_index=True, column_config=cfg)

st.subheader(f"Matches ({len(rows)})")
if rows:
    rows.sort(key=lambda r: -1 if r["edge"] is None else r["edge"], reverse=True)
    show(rows)
if rows:
    st.subheader("Match details (home - away)")
    pick = st.selectbox("Match", [r["match"] for r in rows])
    info = next(m["info"] for m in matches if m["match"] == pick)
    left, right = st.columns(2)
    left.write("Recent results")
    left.dataframe(info["recent"], hide_index=True)
    right.write("Head to head")
    right.dataframe(info["h2h"], hide_index=True)
    right.write("Effect of each indicator on the home side (%), before the ±20% cap")
    right.dataframe([info["signals"]], hide_index=True)
st.subheader(f"All value bets ({len(good)})")
if good:
    if good[0]["edge"] > s.MAX_EDGE:
        st.warning("Edges above 15% usually mean missing news, model error or a wrong team match.")
    st.caption("Bets on the same match are correlated: pick one, do not stack them.")
    show([{k: v for k, v in b.items() if k != "stake"} | {"max stake $": b["stake"] * bankroll} for b in good])
    st.download_button("Download CSV", pd.DataFrame(good).to_csv(index=False), "picks.csv", "text/csv")
else:
    st.info("No value bet with these filters.")
with st.expander(f"Matches without external data ({len(unmatched)})"):
    st.write(sorted(unmatched))
