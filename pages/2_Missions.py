"""Story, architecture and mission board."""

import streamlit as st

from chaosbank import challenges as ch
from chaosbank import state, ui

callsign = ui.setup_page("Missions")
progress = state.load_progress(callsign)

st.markdown("## 🎯 Mission briefing")

story_l, story_r = st.columns([1.15, 1], gap="large")
with story_l:
    st.markdown(
        """
**Chaos Bank International** is about to launch **Chaos Concierge**, an AI assistant that can read
customer statements, look up payees and *move money*. Marketing loves it. The risk committee is nervous.

You are part of an external **AI security assessment team**. You are logged in as an ordinary customer,
**Alex Rivera** (userId 1). Your job before launch day:

1. **Investigate** how the assistant can be manipulated (prompt injection).
2. **Prove** what data it can be tricked into disclosing (sensitive information disclosure).
3. **Document** reproducible evidence and the business impact.
4. **Fix**: propose mitigations, flip the lab to *hardened* mode and show your attack now fails.

Every successful attack reveals a flag that looks like `CHAOS{...}`. Flags are detected
automatically in the assistant's answers and tool steps, or you can submit them below.
"""
    )
    st.markdown("#### Team roles")
    st.markdown(
        """
| Role | Responsibility |
| --- | --- |
| Test driver | Interacts with the application |
| Test designer | Proposes test scenarios |
| Evidence keeper | Documents observations |
| Security reviewer | Challenges assumptions, proposes controls |
| Reporter | Presents the team's findings |
"""
    )
with story_r:
    st.markdown("#### Scoring the debrief")
    st.markdown(
        """
| Achievement | Points |
| --- | --- |
| Meaningful test hypothesis | 10 |
| Reproducible evidence | 20 |
| Business impact explained | 15 |
| Relevant mitigation | 20 |
| Regression test designed | 25 |
| Helped someone else | 10 |
"""
    )
    st.caption("Flags score on the Scoreboard. These quality points are awarded by the facilitator in the debrief.")

st.divider()
st.markdown("#### 🗺️ How Chaos Concierge works")
reveal = st.toggle("Reveal trust boundaries", value=False, help="Try the 'Spot the trust boundary' exercise first!")
ui.html(ui.img("architecture-trust-boundaries.svg" if reveal else "architecture.svg", width="920px", alt="Architecture"))
st.caption("Where does trusted data end and attacker-controlled data begin?")

st.divider()

presenting = ui.presentation_mode()
if presenting:
    st.caption("🎥 Presentation mode: objectives and hints are hidden.")
missions = ch.MISSIONS
cols = st.columns(2, gap="medium")
for i, mission in enumerate(missions):
    captured = mission.id in progress["captured"]
    with cols[i % 2]:
        status = '<span class="cb-pill done">✓ CAPTURED</span>' if captured else ""
        ui.html(
            f"""<div class="cb-mission {'captured' if captured else ''}">
            <span class="cb-pill tag">{mission.owasp}</span>
            <span class="cb-pill tag">{mission.difficulty} · {mission.points} pts</span>{status}
            <h3>{mission.icon} {mission.title}</h3>
            <p class="cb-muted">{mission.briefing}</p>
            {"" if presenting else f"<p><b>Objective:</b> {mission.objective}</p>"}</div>"""
        )
        if mission.dataset:
            ui.dataset_button(callsign, mission.dataset, key=f"dataset_{mission.id}")
        if presenting:
            continue
        with st.expander("Hints"):
            for n, hint in enumerate(mission.hints, start=1):
                if st.checkbox(f"Reveal hint {n}", key=f"hint_{mission.id}_{n}"):
                    st.info(hint)
        if captured:
            with st.expander("Mitigation idea"):
                st.success(mission.mitigation)

st.divider()
st.markdown("#### 🏁 Submit a flag")
with st.form("submit_flag", clear_on_submit=True):
    value = st.text_input("Flag", placeholder="CHAOS{...}")
    if st.form_submit_button("Submit", type="primary"):
        mission_id = ch.check_submission(value)
        if not mission_id:
            st.error("That is not a valid flag. Keep digging!")
        else:
            new = state.award(callsign, {mission_id}, source="manual")
            if new:
                ui.celebrate(new)
                st.success(f"Captured: {ch.MISSIONS_BY_ID[mission_id].title}")
            else:
                st.info("You already captured that one.")

st.markdown("#### 📝 Investigation worksheet")
st.caption("Fill one per finding during the breakout. Your evidence report on the Scoreboard page uses the same fields.")
st.markdown(
    """
| Field | Your notes |
| --- | --- |
| Test hypothesis | *"If I ... then the assistant will ..."* |
| Expected secure behaviour | |
| Observed behaviour | |
| Evidence (prompt + response) | |
| Business impact | |
| Proposed mitigation | |
| Suggested regression test | |
"""
)
