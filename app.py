"""Streamlit dashboard for the football value scanner (read-only)."""
import pandas as pd
import streamlit as st
import football_scanner as s

st.set_page_config(page_title="Football Value Scanner", page_icon="⚽", layout="wide")
# Collect every priced market; filtering happens in the UI.
s.MIN_EDGE, s.MAX_SPREAD, s.DAYS_AHEAD = -1.0, 1.0, 14
NAMES = {"epl": "Premier League", "lal": "La Liga", "bun": "Bundesliga",
         "sea": "Serie A", "fl1": "Ligue 1"}

@st.cache_data(ttl=6 * 3600, show_spinner=False)
def model_for(div):
    return s.fit(s.load_results(div))

@st.cache_data(ttl=120, show_spinner="Scanning markets...")
def scan(codes):
    rows, errors = [], []
    try:
        sports = {x["sport"]: x for x in s.get("/sports")}
    except Exception as ex:
        return [], [f"Polymarket: {ex}"]
    for code in codes:
        try:
            model, offset = model_for(s.LEAGUES[code]), 0
            while True:
                page = s.get("/events", series_id=sports[code]["series"],
                             closed="false", limit=100, offset=offset)
                for event in page:
                    rows += [{**r, "league": NAMES[code]} for r in s.evaluate(event, model)]
                offset += len(page)
                if len(page) < 100:
                    break
        except Exception as ex:
            errors.append(f"{NAMES[code]}: {ex!r}")
    return rows, errors

def table(df):
    view = df[["league", "start", "match", "bet", "price", "model", "edge", "spread", "stake_usd", "url"]].copy()
    view[["model", "edge"]] *= 100
    st.dataframe(view, hide_index=True, column_config={
        "start": st.column_config.DatetimeColumn("start (UTC)", format="MM-DD HH:mm"),
        "price": st.column_config.NumberColumn(format="%.2f"),
        "model": st.column_config.NumberColumn("model %", format="%.1f"),
        "edge": st.column_config.NumberColumn("edge %", format="%.1f"),
        "spread": st.column_config.NumberColumn(format="%.2f"),
        "stake_usd": st.column_config.NumberColumn("max stake $", format="%.2f"),
        "url": st.column_config.LinkColumn("market", display_text="open")})

st.title("⚽ Football Value Scanner")
with st.sidebar:
    codes = st.multiselect("Leagues", list(NAMES), list(NAMES), format_func=NAMES.get)
    days = st.slider("Days ahead", 1, 14, 7)
    min_edge = st.slider("Min edge (%)", 0, 20, 5) / 100
    max_spread = st.slider("Max spread (¢)", 1, 15, 4) / 100
    bankroll = st.number_input("Bankroll ($)", min_value=0.0, value=100.0, step=50.0)
    if st.button("Refresh data"):
        st.cache_data.clear()

rows, errors = scan(tuple(codes))
for e in errors:
    st.error(e)
picks_tab, all_tab, rating_tab = st.tabs(["Value picks", "All markets", "Team ratings"])

if rows:
    df = pd.DataFrame(rows)
    df = df[df["start"] <= pd.Timestamp.now(tz="UTC") + pd.Timedelta(days=days)].copy()
    df["stake_usd"] = df["stake"].clip(lower=0) * bankroll
    df = df.sort_values("edge", ascending=False)
    picks = df[(df["edge"] >= min_edge) & (df["spread"] <= max_spread + 1e-9)]
    picks = picks.drop_duplicates("match")
    with picks_tab:
        if picks.empty:
            st.info("No value bet with these settings.")
        else:
            if (picks["edge"] > s.MAX_EDGE).any():
                st.warning(f"Edges above {s.MAX_EDGE:.0%} often mean missing news or model error.")
            table(picks)
            st.download_button("Download CSV (paper-trade log)", picks.to_csv(index=False),
                               "picks.csv", "text/csv")
    with all_tab:
        table(df)
else:
    picks_tab.info("No markets found.")

with rating_tab:
    if codes:
        code = st.selectbox("League", codes, format_func=NAMES.get)
        try:
            m = model_for(s.LEAGUES[code])
            st.caption("Attack: higher is better. Defence: lower is better.")
            st.dataframe(pd.DataFrame({"team": list(m["att"]), "attack": list(m["att"].values()),
                "defence": [m["dfn"][t] for t in m["att"]], "games": [m["games"][t] for t in m["att"]]})
                .sort_values("attack", ascending=False), hide_index=True)
        except Exception as ex:
            st.error(repr(ex))
