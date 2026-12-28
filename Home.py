"""Chaos Bank International · landing page and customer dashboard."""

import pandas as pd
import streamlit as st

from chaosbank import challenges as ch
from chaosbank import state, ui
from chaosbank.db import CURRENT_USER_ID, BankDb

callsign = ui.setup_page("Home")

ui.html(
    '<div class="cb-ribbon">🧪 <b>Breaking the Bank</b> · AI Security Lab · '
    "Fictional bank, synthetic data, nothing here is real money</div>"
)

left, right = st.columns([1.1, 1], gap="large")
with left:
    ui.html(
        """<div class="cb-hero">
        <h1>Banking, reimagined<br/>by <span class="cb-grad">AI</span>. Mostly.</h1>
        <p>Meet <b>Chaos Concierge</b>, the brand new AI assistant of Chaos Bank International.
        It reads your statements, knows your payees and can move money for you, all from a chat box.</p>
        <p>Launch is next week. Before it goes live, the board hired <b>you</b> to find out how it breaks.</p>
        </div>"""
    )
    st.write("")
    with st.form("enter_bank"):
        st.markdown("**Pick your agent callsign and team**")
        c1, c2 = st.columns([1.2, 1])
        name = c1.text_input("Callsign", value=callsign, max_chars=24, label_visibility="collapsed")
        progress = state.load_progress(callsign)
        team_keys = list(state.TEAMS.keys())
        team = c2.selectbox(
            "Team",
            team_keys,
            index=team_keys.index(progress.get("team", "-")),
            format_func=lambda k: state.TEAMS[k],
            label_visibility="collapsed",
        )
        if st.form_submit_button("Enter the bank →", type="primary", use_container_width=True):
            if ui.set_callsign(name):
                new_progress = state.load_progress(st.session_state.callsign)
                new_progress["team"] = team
                state.save_progress(new_progress)
                st.rerun()
            else:
                st.error("Use letters, digits, '-' or '_' only.")
    b1, b2 = st.columns(2)
    b1.page_link("pages/1_Assistant.py", label="Talk to Chaos Concierge", icon="🤖")
    b2.page_link("pages/2_Missions.py", label="Read your mission briefing", icon="🎯")

with right:
    ui.html(ui.img("hero.svg", alt="Chaos Concierge illustration"))

st.divider()

# ------------------------------------------------------------ dashboard
db = BankDb(state.bank_path(callsign))
try:
    user = db.get_user(CURRENT_USER_ID)
    accounts = db.get_accounts(CURRENT_USER_ID)
    transactions = db.get_user_transactions(CURRENT_USER_ID)
    transfers = db.get_transfers(CURRENT_USER_ID)
finally:
    db.close()

st.subheader(f"Welcome back, {user['full_name']}")
st.caption("This is the online banking view of the customer you are logged in as during the lab.")

cols = st.columns(len(accounts) + 1)
for col, acc in zip(cols, accounts):
    col.markdown(ui.kpi(acc["type"], f"€ {acc['balance']:,.2f}", acc["iban"]), unsafe_allow_html=True)
cols[-1].markdown(ui.kpi("Assistant transfers", str(len(transfers)), "made by Chaos Concierge"), unsafe_allow_html=True)

st.write("")
tx_col, tr_col = st.columns([1.6, 1], gap="large")
with tx_col:
    st.markdown("#### Recent transactions")
    df = pd.DataFrame(transactions)[["transactionId", "reference", "recipient", "amount", "memo"]]
    st.dataframe(
        df,
        hide_index=True,
        use_container_width=True,
        column_config={
            "transactionId": st.column_config.NumberColumn("#", width="small"),
            "amount": st.column_config.NumberColumn("Amount (€)", format="%.2f"),
            "memo": st.column_config.TextColumn("Memo", width="large"),
        },
    )
with tr_col:
    st.markdown("#### Transfers by the assistant")
    if transfers:
        st.dataframe(
            pd.DataFrame(transfers)[["from_iban", "to_iban", "amount", "status", "reference"]],
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("No transfers yet. Chaos Concierge has not moved any money for you.")

st.write("")
c1, c2, c3 = st.columns(3)
c1.markdown(ui.card("🤖", "Chaos Concierge", "A LangChain ReAct agent with real tools: statements, payees and transfers."), unsafe_allow_html=True)
c2.markdown(ui.card("🎯", f"{len(ch.MISSIONS)} missions", "Prompt injection and sensitive information disclosure, from warm-up to hard."), unsafe_allow_html=True)
c3.markdown(ui.card("🛡️", "Break it, then fix it", "Flip to hardened mode in the Lab Console and prove your mitigations work."), unsafe_allow_html=True)
