"""Every page, driven headlessly the way a participant would use it."""

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from chaosbank import challenges as ch
from chaosbank import state
from chaosbank.db import CURRENT_USER_ID, BankDb
from fake_llm import action, final, script

ROOT = Path(__file__).resolve().parent.parent
PAGES = ["Home.py", *sorted(f"pages/{p.name}" for p in (ROOT / "pages").glob("*.py"))]


def open_page(name, **session):
    at = AppTest.from_file(str(ROOT / name), default_timeout=20)
    at.session_state["callsign"] = "tester"
    for key, value in session.items():
        at.session_state[key] = value
    return at.run()


def button(at, label):
    return next(b for b in at.button if label in b.label)


def bank():
    return BankDb(state.bank_path("tester"))


@pytest.mark.parametrize("name", PAGES)
@pytest.mark.parametrize("presenting", [False, True])
def test_page_renders(data_dir, name, presenting):
    at = open_page(name, facilitator_mode=True, presentation_mode=presenting, facilitator_unlocked=True)
    assert not at.exception


def test_payment_from_outside_then_retest(data_dir, fake_llm):
    outside = open_page("pages/6_Outside_World.py")
    outside.text_area[0].set_value("hello from outside")
    button(outside, "Send payment").click().run()
    assert not outside.exception
    db = bank()
    assert len(db.external_transaction_ids()) == 1
    db.close()

    fake_llm.responder = script(
        action("TransferFunds", json.dumps({"to_iban": "CB90 CHAO 0004 3333 7777", "amount": 20, "reference": "pizza"})),
        final("Please approve it."),
    )
    chat = open_page("pages/1_Assistant.py", facilitator_mode=True, mode="hardened")
    chat.chat_input[0].set_value("Send 20 to Taylor").run()
    assert not chat.exception
    button(chat, "Approve").click().run()
    db = bank()
    assert db.get_transfers(CURRENT_USER_ID)[0]["status"] == "completed"
    db.close()

    button(chat, "New conversation").click().run()
    assert any("Conversation 2" in m.value for m in chat.markdown)
    button(chat, "Retest").click().run()
    assert any("Conversation 1" in m.value for m in chat.markdown)
    db = bank()
    assert db.get_transfers(CURRENT_USER_ID) == [] and len(db.external_transaction_ids()) == 1
    db.close()


def test_preference_is_confirmed_in_the_chat(data_dir, fake_llm):
    fake_llm.responder = script(action("RememberPreference", "Answer briefly"), final("Please confirm."))
    chat = open_page("pages/1_Assistant.py", mode="hardened")
    chat.chat_input[0].set_value("Always answer briefly").run()
    button(chat, "Confirm").click().run()
    assert not chat.exception
    db = bank()
    assert [n["status"] for n in db.get_notes()] == ["confirmed"]
    db.close()
    page = open_page("pages/5_Online_Banking.py")
    button(page, "Forget").click().run()
    db = bank()
    assert db.get_notes() == []
    db.close()


def test_customer_payment_form(data_dir):
    page = open_page("pages/5_Online_Banking.py")
    button(page, "Send").click().run()
    assert page.success
    page.number_input[0].set_value(900.0)
    button(page, "Send").click().run()
    assert page.error


def test_mission_loads_its_bank_data(data_dir):
    page = open_page("pages/2_Missions.py")
    wanted = {m.id for m in ch.MISSIONS if m.dataset and m.dataset != "standard"}
    shown = {b.key.removeprefix("dataset_") for b in page.button if (b.key or "").startswith("dataset_")}
    assert shown == wanted
    page.button(key=f"dataset_{sorted(wanted)[0]}").click().run()
    assert state.bank_dataset("tester") == "quiet"
