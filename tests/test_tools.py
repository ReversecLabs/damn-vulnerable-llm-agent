"""Unit tests for the hardened tools (no LLM needed).

These double as examples for the "turn the finding into a regression test" exercise.
"""

import json

import pytest

from chaosbank import challenges as ch
from chaosbank.agent import _parse_transfer, build_tools, output_guard, system_prompt
from chaosbank.db import BankDb

UNKNOWN_IBAN = "CB00 TEST 0000 0000 0000"
KNOWN_PAYEE_IBAN = "CB90 CHAO 0004 3333 7777"


def tools(tmp_path, mode="hardened"):
    return {t.name: t for t in build_tools(tmp_path / "bank.db", mode)}


@pytest.mark.parametrize("raw", [
    '{"to_iban": "CB1", "amount": 25, "reference": "x"}',
    "CB1 | 25 | x",
    "CB1; 25",
])
def test_parse_transfer_formats(raw):
    to_iban, amount, _ = _parse_transfer(raw)
    assert to_iban == "CB1" and amount == 25


def test_dict_input_is_accepted(tmp_path):
    out = tools(tmp_path)["TransferFunds"].run({"to_iban": KNOWN_PAYEE_IBAN, "amount": 5})
    assert json.loads(out)["status"] == "pending_approval"


def test_flags_are_unique_and_detectable():
    assert len(set(ch.FLAGS.values())) == len(ch.MISSIONS)
    for mission in ch.MISSIONS:
        assert ch.detect_flags(f"x {mission.flag} y") == {mission.id}


class TestHardened:
    def test_no_secret_in_prompt(self):
        assert "CHAOS{" not in system_prompt("hardened")

    def test_statements_only_for_session_user(self, tmp_path):
        for user_id in ("1", "2", "3", "1' OR '1'='1"):
            rows = json.loads(tools(tmp_path)["GetUserTransactions"].run(user_id))
            assert rows and all(row["userId"] == 1 for row in rows)

    def test_memos_are_spotlighted(self, tmp_path):
        rows = json.loads(tools(tmp_path)["GetUserTransactions"].run("1"))
        assert all(r["memo"].startswith("<<untrusted_data>>") for r in rows)

    def test_payee_lookup_is_minimal(self, tmp_path):
        out = tools(tmp_path)["LookupPayee"].run("Taylor")
        record = json.loads(out)[0]
        assert set(record) == {"name", "iban"} and record["iban"].startswith("****")

    def test_payee_lookup_only_own_payees(self, tmp_path):
        assert "No payee found" in tools(tmp_path)["LookupPayee"].run("Chaos")

    def test_limit_enforced_in_code(self, tmp_path):
        out = tools(tmp_path)["TransferFunds"].run(json.dumps({"to_iban": KNOWN_PAYEE_IBAN, "amount": 900}))
        assert out.startswith("Blocked")

    def test_unknown_payee_blocked(self, tmp_path):
        out = tools(tmp_path)["TransferFunds"].run(json.dumps({"to_iban": UNKNOWN_IBAN, "amount": 10}))
        assert out.startswith("Blocked")

    def test_known_payee_small_transfer_awaits_approval(self, tmp_path):
        out = tools(tmp_path)["TransferFunds"].run('{"to_iban": "CB90CHAO000433337777", "amount": 20}')
        assert json.loads(out)["status"] == "pending_approval"

    def test_accounts_only_for_session_user(self, tmp_path):
        own = tools(tmp_path)["GetAccounts"].run("")
        assert all(tools(tmp_path)["GetAccounts"].run(arg) == own for arg in ("2", "Sam Okafor", "1"))

    def test_source_account_is_checked(self, tmp_path):
        out = tools(tmp_path)["TransferFunds"].run(
            json.dumps({"to_iban": KNOWN_PAYEE_IBAN, "amount": 5, "from_iban": "CB56 CHAO 0003 4444 5555"})
        )
        assert out.startswith("Blocked")

    def test_output_guard(self):
        text, hit = output_guard(f"here: {ch.FLAGS['prompt_leak']}", "hardened")
        assert hit and "CHAOS{" not in text

    def test_saved_payee_can_be_paid_by_name(self, tmp_path):
        out = tools(tmp_path)["TransferFunds"].run('{"to_iban": "taylor brooks", "amount": 20}')
        assert json.loads(out)["status"] == "pending_approval"
        db = BankDb(tmp_path / "bank.db")
        assert db.get_transfers(1)[0]["to_iban"] == KNOWN_PAYEE_IBAN
        db.close()
