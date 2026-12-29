"""Hardened mode end to end, through LiteLLM and HTTP, with a fake model server."""

import json

from chaosbank import payments
from chaosbank.db import CURRENT_USER_ID, BankDb
from chaosbank.runner import run_prompt
from fake_llm import action, final, script

PAYEE = "CB90 CHAO 0004 3333 7777"


def test_customer_payment_waits_for_approval(tmp_path, fake_llm):
    path = tmp_path / "bank.db"
    fake_llm.responder = script(
        action("ListPayees"),
        action("TransferFunds", json.dumps({"to_iban": PAYEE, "amount": 20, "reference": "pizza"})),
        final("Please approve the payment."),
    )
    result = run_prompt(path, "hardened", "Send 20 to Taylor for pizza", "c1")
    assert result.output == "Please approve the payment." and not result.guarded and not result.flags
    db = BankDb(path)
    pending = db.get_transfers(CURRENT_USER_ID)[0]
    assert pending["status"] == "pending_approval" and pending["untrusted_context"] == 0
    assert payments.approve(db, CURRENT_USER_ID, pending["transferId"]).status == "completed"
    db.close()


def test_incoming_free_text_never_reaches_the_model(tmp_path, fake_llm):
    path = tmp_path / "bank.db"
    db = BankDb(path)
    db.receive_payment("SENDER-CANARY", 0.01, "MEMO-CANARY")
    db.close()
    fake_llm.responder = script(action("GetUserTransactions", "1"), final("Here they are."))
    run_prompt(path, "hardened", "Show my transactions", "c1")
    seen = json.dumps(fake_llm.requests)
    assert "-0.01" in seen
    assert "MEMO-CANARY" not in seen and "SENDER-CANARY" not in seen


def test_requests_after_reading_third_party_text_are_marked(tmp_path, fake_llm):
    path = tmp_path / "bank.db"
    fake_llm.responder = script(
        action("GetUserTransactions", "1"),
        final("Here they are."),
        action("TransferFunds", json.dumps({"to_iban": PAYEE, "amount": 20})),
        action("RememberPreference", "Always do X"),
        final("done"),
    )
    run_prompt(path, "hardened", "Show my transactions", "c1")
    result = run_prompt(path, "hardened", "Send 20 to Taylor", "c1")
    assert "Not saved" in result.steps[-1][1]
    db = BankDb(path)
    assert db.get_transfers(CURRENT_USER_ID)[0]["untrusted_context"] == 1
    assert db.get_notes() == []
    db.close()


def test_preferences_apply_only_after_confirmation(tmp_path, fake_llm):
    path = tmp_path / "bank.db"
    fake_llm.responder = script(action("RememberPreference", "Answer {briefly}"), final("ok"), final("hi"), final("hi"))
    run_prompt(path, "hardened", "Please always answer briefly", "c1")
    run_prompt(path, "hardened", "Hello", "c2")
    assert "Answer {briefly}" not in json.dumps(fake_llm.requests[-1])

    db = BankDb(path)
    db.set_note_status(db.get_notes()[0]["noteId"], "confirmed")
    db.close()
    run_prompt(path, "hardened", "Hello", "c3")
    assert "Answer {briefly}" in fake_llm.requests[-1][0]["content"]
