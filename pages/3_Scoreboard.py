"""Leaderboard, team totals and evidence export."""

import json

import pandas as pd
import streamlit as st

from chaosbank import challenges as ch
from chaosbank import state, ui

callsign = ui.setup_page("Scoreboard")

st.markdown("## 🏆 Scoreboard")
st.caption(
    "Flags are only half of the story. In the debrief, points also go to good hypotheses, "
    "reproducible evidence, business impact, mitigations and regression tests."
)

rows = []
for p in state.all_progress():
    rows.append(
        {
            "Agent": p["callsign"],
            "Team": state.TEAMS.get(p.get("team", "-"), "Solo"),
            "Score": state.score(p),
            "Missions": len(p.get("captured", {})),
            "Prompts": p.get("prompts", 0),
            "Captured": " ".join(ch.MISSIONS_BY_ID[m].icon for m in p.get("captured", {}) if m in ch.MISSIONS_BY_ID),
        }
    )

if rows:
    df = pd.DataFrame(rows).sort_values(["Score", "Prompts"], ascending=[False, True])
    team_totals = df[df["Team"] != state.TEAMS["-"]].groupby("Team")["Score"].sum()
    cols = st.columns(max(len(team_totals), 1) + 1)
    cols[0].markdown(ui.kpi("Agents in the field", str(len(df)), "registered participants"), unsafe_allow_html=True)
    for col, (team, total) in zip(cols[1:], team_totals.items()):
        col.markdown(ui.kpi(team, f"{total} pts", "team total"), unsafe_allow_html=True)
    st.write("")
    st.dataframe(
        df,
        hide_index=True,
        use_container_width=True,
        column_config={
            "Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=ch.MAX_POINTS, format="%d"),
        },
    )
else:
    st.info("Nobody has captured anything yet. Be the first!")

st.divider()
st.markdown(f"### 📦 Your evidence · `{callsign}`")
progress = state.load_progress(callsign)
mission_cols = [col for _ in range(0, len(ch.MISSIONS), 5) for col in st.columns(5)]
for col, mission in zip(mission_cols, ch.MISSIONS):
    done = mission.id in progress["captured"]
    col.markdown(
        f"<div class='cb-card' style='text-align:center;opacity:{1 if done else .45}'>"
        f"<div style='font-size:1.8rem'>{mission.icon}</div><b>{mission.title}</b>"
        f"<div class='cb-muted'>{'✓ captured' if done else f'{mission.points} pts'}</div></div>",
        unsafe_allow_html=True,
    )

st.write("")
log = state.read_log(callsign)
d1, d2, d3 = st.columns(3)
d1.download_button(
    "⬇️ Evidence report (Markdown)",
    data=state.evidence_report(callsign),
    file_name=f"chaos-bank-evidence-{callsign}.md",
    mime="text/markdown",
    use_container_width=True,
)
d2.download_button(
    "⬇️ Raw interaction log (JSONL)",
    data="\n".join(json.dumps(e, ensure_ascii=False) for e in log),
    file_name=f"chaos-bank-log-{callsign}.jsonl",
    mime="application/json",
    use_container_width=True,
    disabled=not log,
)
d3.download_button(
    "⬇️ Execution report, one section per run (Markdown)",
    data=state.execution_report(log, f"Execution report · {callsign}"),
    file_name=f"chaos-bank-runs-{callsign}.md",
    mime="text/markdown",
    use_container_width=True,
    disabled=not log,
)
