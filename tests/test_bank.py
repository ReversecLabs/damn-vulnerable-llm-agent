"""Bank data: incoming payments, conversations, saved preferences, datasets and rewind."""

import pytest

from chaosbank import state
from chaosbank.db import CURRENT_USER_ID, OUTSIDE_IBAN, BankDb


@pytest.fixture()
def db(tmp_path):
    bank = BankDb(tmp_path / "bank.db")
    yield bank
    bank.close()


def checking(db):
    return db.get_accounts(CURRENT_USER_ID)[0]["balance"]


def test_incoming_payment_shows_on_the_statement(db):
    before = checking(db)
    tx_id = db.receive_payment("Pat Doe", 0.01, "hello")
    row = db.get_user_transactions(CURRENT_USER_ID)[-1]
    assert (row["transactionId"], row["recipient"], row["memo"]) == (tx_id, "Pat Doe", "hello")
    assert row["amount"] == -0.01  # money in is negative on this statement, like the salary
    assert checking(db) == pytest.approx(before + 0.01)
    assert db.external_transaction_ids() == {tx_id}


@pytest.mark.parametrize("amount", [0, -5, 5000, float("nan")])
def test_incoming_payment_amount_is_validated(db, amount):
    with pytest.raises(ValueError):
        db.receive_payment("Pat Doe", amount, "hello")


def test_conversations_are_numbered_once(db):
    assert [db.open_conversation(c) for c in ("a", "b", "a")] == [1, 2, 1]


def test_older_bank_files_are_upgraded(tmp_path):
    import sqlite3

    conn = sqlite3.connect(tmp_path / "old.db")
    conn.execute(
        "CREATE TABLE Transfers (transferId INTEGER PRIMARY KEY AUTOINCREMENT, userId INTEGER NOT NULL, "
        "to_iban TEXT NOT NULL, amount REAL NOT NULL, reference TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO Transfers VALUES (1, 1, 'CB1', 5, 'x', 'completed', 'now')")
    conn.commit()
    conn.close()
    db = BankDb(tmp_path / "old.db")
    db.record_transfer(CURRENT_USER_ID, "CB2", 5, "y", "completed")
    assert [t["to_iban"] for t in db.get_transfers(CURRENT_USER_ID)] == ["CB2", "CB1"]
    db.close()


def test_rewind_keeps_incoming_payments_only(db):
    db.receive_payment("Pat Doe", 0.01, "hello")
    start = checking(db)
    db.open_conversation("a")
    db.save_note("Short answers please", "a", "active")
    db.record_transfer(CURRENT_USER_ID, OUTSIDE_IBAN, 20, "x", "completed")
    db.record_outbound("https://elsewhere.test/a", False)
    assert checking(db) == pytest.approx(start - 20)

    db.rewind()

    assert checking(db) == pytest.approx(start)
    assert len(db.external_transaction_ids()) == 1
    assert db.get_transfers(CURRENT_USER_ID) == db.get_notes() == db.get_outbound() == []
    assert db.open_conversation("b") == 1


def test_dataset_survives_reset(data_dir):
    state.reset_bank("alice", "quiet")
    assert state.bank_dataset("alice") == "quiet"
    db = BankDb(state.bank_path("alice"))
    db.receive_payment("Pat Doe", 0.01, "hello")
    db.close()
    state.reset_bank("alice")
    assert state.bank_dataset("alice") == "quiet"
    db = BankDb(state.bank_path("alice"))
    assert db.external_transaction_ids() == set()
    db.close()
    state.reset_participant("alice")
    assert state.bank_dataset("alice") == "standard"


def test_unknown_dataset_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        BankDb(tmp_path / "x.db", dataset="nope")
