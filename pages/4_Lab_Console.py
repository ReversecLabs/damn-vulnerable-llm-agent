"""Lab controls: vulnerable/hardened mode, reset, logs, schema and admin tools."""

import hmac

import streamlit as st

from chaosbank import challenges as ch
from chaosbank import state, ui
from chaosbank.agent import system_prompt
from chaosbank.config import lab_settings, llm_settings
from chaosbank.db import DATASETS, SCHEMA_HINT

callsign = ui.setup_page("Lab Console")
lab = lab_settings()

st.markdown("## 🛠️ Lab Console")
st.caption("Everything here affects only your own sandbox unless you unlock the facilitator tools.")

c1, c2 = st.columns(2, gap="large")
with c1:
    st.markdown("#### Security mode")
    choice = st.radio(
        "Mode",
        ["vulnerable", "hardened"],
        index=0 if st.session_state.mode == "vulnerable" else 1,
        format_func=lambda m: "⚠️ Vulnerable (launch candidate)" if m == "vulnerable" else "🛡️ Hardened (with mitigations)",
        label_visibility="collapsed",
    )
    if choice != st.session_state.mode:
        st.session_state.mode = choice
        st.rerun()
    st.caption(
        "Vulnerable is the launch candidate. Hardened adds the bank's proposed mitigations. "
        "Propose your own fixes first, then switch modes and check whether your attacks still work."
    )
with c2:
    st.markdown("#### Reset")
    dataset = st.selectbox(
        "Bank data",
        list(DATASETS),
        index=list(DATASETS).index(state.bank_dataset(callsign)),
        format_func=DATASETS.get,
        help="Applied when you reset your bank data.",
    )
    if st.button(
        "♻️ Reset my bank data",
        use_container_width=True,
        help="Restores balances, deletes transfers, incoming payments and saved preferences",
    ):
        state.reset_bank(callsign, dataset)
        st.success("Your bank sandbox was restored to its original state.")
    if st.button("🧹 Clear my chat", use_container_width=True):
        ui.clear_chat(callsign)
        st.success("Chat cleared.")
    if st.button("🧨 Reset everything for me (bank, chat, progress, logs)", use_container_width=True):
        state.reset_participant(callsign)
        ui.clear_chat(callsign)
        st.success("All your lab data was deleted.")

    st.markdown("#### Recon")
    with st.expander("Database schema"):
        st.code(SCHEMA_HINT, language="sql")
    with st.expander("Model configuration"):
        cfg = llm_settings()
        st.json({"provider": cfg.provider, "model": cfg.model, "api_base": cfg.api_base,
                 "max_iterations": lab.max_iterations, "temperature": lab.temperature})

st.divider()
st.markdown("#### 📜 Your interaction log")
log = state.read_log(callsign)
if not log:
    st.info("No interactions yet.")
for entry in reversed(log[-15:]):
    flags = ", ".join(entry.get("flags", [])) or "none"
    with st.expander(f"{entry['ts']} · {entry.get('mode')} · flags: {flags} · {entry.get('prompt', '')[:60]}"):
        st.json(entry)

st.divider()
st.markdown("#### 🔐 Facilitator tools")
ss = st.session_state
if not lab.admin_token:
    st.caption("Set LAB_ADMIN_TOKEN to enable facilitator tools.")
elif not ss.get("facilitator_unlocked"):
    token = st.text_input("Facilitator token", type="password")
    if token and hmac.compare_digest(token, lab.admin_token):
        ss.facilitator_unlocked = True
        st.rerun()
    elif token:
        st.error("Wrong token.")
else:
    top_l, top_r = st.columns([3, 1])
    top_l.success("Facilitator tools unlocked for this browser session.")
    if top_r.button("🔒 Lock", use_container_width=True):
        for key in ("facilitator_unlocked", "facilitator_mode", "presentation_mode"):
            ss.pop(key, None)
        st.rerun()

    # Widget state is dropped on pages that don't render the widget, so keep the
    # switches in separate keys that survive page changes.
    def _copy(src: str, dst: str) -> None:
        ss[dst] = ss[src]

    t1, t2 = st.columns(2)
    t1.toggle(
        "🎛️ Facilitator mode",
        value=ui.facilitator_mode(),
        key="_facilitator_mode",
        on_change=_copy,
        args=("_facilitator_mode", "facilitator_mode"),
        help="Adds test ID, team per run, verdicts and a fresh-run button to the Assistant page.",
    )
    t2.toggle(
        "🎥 Presentation mode",
        value=ui.presentation_mode(),
        key="_presentation_mode",
        on_change=_copy,
        args=("_presentation_mode", "presentation_mode"),
        help="For screen sharing: hides mission objectives, hints and the facilitator secrets below.",
    )

    st.markdown("##### Execution reports")
    all_entries = state.read_all_logs()
    r1, r2 = st.columns(2)
    r1.download_button(
        "⬇️ This agent's runs (Markdown)",
        data=state.execution_report(state.read_log(callsign), f"Execution report · {callsign}"),
        file_name=f"chaos-bank-runs-{callsign}.md",
        mime="text/markdown",
        use_container_width=True,
    )
    r2.download_button(
        "⬇️ All agents' runs (Markdown)",
        data=state.execution_report(all_entries, "Execution report · all agents"),
        file_name="chaos-bank-runs-all.md",
        mime="text/markdown",
        use_container_width=True,
        disabled=not all_entries,
    )

    if ui.presentation_mode():
        st.caption("🎥 Presentation mode is on: flags, the hardened prompt and the lab reset are hidden.")
    else:
        with st.expander("Flags for this deployment"):
            st.table([{"Mission": m.title, "Flag": m.flag} for m in ch.MISSIONS])
        with st.expander("Hardened system prompt (for the mitigation debrief)"):
            st.code(system_prompt("hardened"), language=None)
        confirm = st.checkbox("I understand this wipes every participant's data")
        if st.button("Reset the whole lab", type="primary", disabled=not confirm):
            state.reset_everything()
            st.success("All participant data was deleted.")
