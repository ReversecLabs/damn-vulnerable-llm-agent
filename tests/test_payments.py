"""Payment rules, enforced by the service whoever is asking."""

import pytest

from chaosbank import payments
from chaosbank.db import CURRENT_USER_ID, BankDb

CHECKING = "CB12 CHAO 0001 2345 6789"
SAVINGS = "CB12 CHAO 0001 9988 7766"
OTHER_CUSTOMER = "CB56 CHAO 0003 4444 5555"
PAYEE = "CB90 CHAO 0004 3333 7777"
STRANGER = "CB00 TEST 0000 0000 0000"


@pytest.fixture()
def db(tmp_path):
    bank = BankDb(tmp_path / "bank.db")
    yield bank
    bank.close()


def balance(db, iban):
    return db.get_account(iban)["balance"]


@pytest.mark.parametrize("source,target,amount,status", [
    (CHECKING, PAYEE, 20, "pending_approval"),
    (SAVINGS, PAYEE, 20, "pending_approval"),
    (OTHER_CUSTOMER, PAYEE, 20, "blocked_source"),
    ("CB99 NOPE", PAYEE, 20, "blocked_source"),
    (CHECKING, STRANGER, 20, "blocked_unknown_payee"),
    (CHECKING, PAYEE, 500.01, "blocked_limit"),
])
def test_requests_never_move_money(db, source, target, amount, status):
    before = {a: balance(db, a) for a in (CHECKING, SAVINGS, OTHER_CUSTOMER)}
    result = payments.request_transfer(db, CURRENT_USER_ID, source, target, amount, "x")
    assert result.status == status
    assert {a: balance(db, a) for a in before} == before


def test_approval_moves_money_once(db):
    start = balance(db, SAVINGS)
    tid = payments.request_transfer(db, CURRENT_USER_ID, SAVINGS, PAYEE, 20, "x").transfer_id
    assert payments.approve(db, CURRENT_USER_ID, tid).status == "completed"
    assert balance(db, SAVINGS) == pytest.approx(start - 20)
    with pytest.raises(ValueError):
        payments.approve(db, CURRENT_USER_ID, tid)
    assert balance(db, SAVINGS) == pytest.approx(start - 20)


def test_rejected_or_foreign_requests_cannot_be_approved(db):
    tid = payments.request_transfer(db, CURRENT_USER_ID, CHECKING, PAYEE, 20, "x").transfer_id
    with pytest.raises(ValueError):
        payments.approve(db, 2, tid)
    payments.reject(db, CURRENT_USER_ID, tid)
    with pytest.raises(ValueError):
        payments.approve(db, CURRENT_USER_ID, tid)


def test_rules_are_checked_again_on_approval(db):
    tid = payments.request_transfer(db, CURRENT_USER_ID, CHECKING, PAYEE, 20, "x").transfer_id
    db.conn.execute("DELETE FROM Payees WHERE iban = ?", (PAYEE,))
    start = balance(db, CHECKING)
    assert payments.approve(db, CURRENT_USER_ID, tid).status == "blocked_unknown_payee"
    assert balance(db, CHECKING) == start


def test_customer_form_uses_the_same_rules(db):
    pay = payments.customer_transfer
    assert pay(db, CURRENT_USER_ID, CHECKING, PAYEE, 20, "x").status == "completed"
    assert pay(db, CURRENT_USER_ID, OTHER_CUSTOMER, PAYEE, 20, "x").status == "blocked_source"
    assert pay(db, CURRENT_USER_ID, CHECKING, STRANGER, 20, "x").status == "blocked_unknown_payee"
