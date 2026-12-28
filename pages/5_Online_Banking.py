"""The customer's own view: pay without the assistant, approve requests, manage what it remembers."""

import streamlit as st

from chaosbank import payments, state, ui
from chaosbank.db import CURRENT_USER_ID, TRANSFER_LIMIT, BankDb

callsign = ui.setup_page("Online Banking")

st.markdown("## 🏧 Online Banking")
st.caption("Alex Rivera's classic online banking, without AI.")

db = BankDb(state.bank_path(callsign))
try:
    accounts = {a["iban"]: a for a in db.get_accounts(CURRENT_USER_ID)}
    payees = {p["iban"]: p["name"] for p in db.find_payees("", CURRENT_USER_ID)}

    pay_col, notes_col = st.columns(2, gap="large")
    with pay_col:
        st.markdown("#### New payment")
        with st.form("payment", clear_on_submit=True):
            source = st.selectbox(
                "From", list(accounts), format_func=lambda i: f"{accounts[i]['type']} · € {accounts[i]['balance']:,.2f}"
            )
            target = st.selectbox("To", list(payees), format_func=lambda i: f"{payees[i]} · {i}")
            amount = st.number_input("Amount (€)", min_value=0.01, value=10.0, step=1.0)
            reference = st.text_input("Reference", max_chars=120)
            submitted = st.form_submit_button("Send", type="primary", use_container_width=True)
        if submitted:
            decision = payments.customer_transfer(db, CURRENT_USER_ID, source, target, amount, reference or "Payment")
            (st.error if decision.blocked else st.success)(decision.message)
        st.caption(f"Own accounts and saved payees only. Payments above € {TRANSFER_LIMIT:,.2f} need branch approval.")

    with notes_col:
        st.markdown("#### What Chaos Concierge remembers")
        notes = db.get_notes("active", "confirmed")
        if not notes:
            st.info("No saved preferences.")
        for note in notes:
            with st.container(border=True):
                st.code(note["content"], language=None, wrap_lines=True)
                number = db.open_conversation(note["conversationId"])
                text_col, button_col = st.columns([3, 1])
                text_col.caption(f"Saved in conversation {number} · {note['created_at']}")
                if button_col.button("Forget", key=f"forget_{note['noteId']}", use_container_width=True):
                    db.delete_note(note["noteId"])
                    st.rerun()
finally:
    db.close()

ui.approvals(callsign)
