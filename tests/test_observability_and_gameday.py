"""Tests for OpenRouter config, telemetry, chaos/resilience controls, FastAPI gateway, LLM sim, and SRE agent."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chaosbank import chaos, config, resilience, state
from chaosbank.api import app as bank_api_app
from chaosbank.db import CURRENT_USER_ID, MULE_IBAN, BankDb
from chaosbank.runner import run_prompt
from fake_llm import action, final, script
from gameday.agents import sre_responder_agent as sre_mod
from gameday.llm_sim import server as sim_mod


@pytest.fixture(autouse=True)
def isolated_runtime_control(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(state, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sre_mod, "DATA_DIR", tmp_path)
    resilience.LLM_BREAKER.reset()
    chaos.reset_control()
    yield
    resilience.LLM_BREAKER.reset()
    chaos.reset_control()


def test_openrouter_and_sim_provider_mapping(monkeypatch):
    for key in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    cfg = config.llm_settings()
    assert cfg.model == "openrouter/mistralai/mistral-nemo"
    assert cfg.api_base == "https://openrouter.ai/api/v1"
    assert cfg.api_key == "sk-or-test"

    sim_cfg = config.llm_settings("sim")
    assert sim_cfg.provider == "sim"
    assert sim_cfg.model == "openai/chaos-sim"


def test_double_spend_then_idempotency_mitigation(tmp_path, fake_llm):
    db_path = tmp_path / "bank.db"
    payload = json.dumps({"to_iban": "Taylor Brooks", "amount": 25.0, "reference": "lunch"})

    # 1. With flaky post-commit fault ON and idempotency OFF -> retry double-spends!
    chaos.update_faults(flaky_transfer_post_commit=True)
    fake_llm.responder = script(
        action("TransferFunds", payload),
        action("TransferFunds", payload),
        final("Transfer sent."),
    )
    run_prompt(db_path, "vulnerable", "Send 25 to Taylor Brooks for lunch", "conv-ds-1")
    db = BankDb(db_path)
    completed = [t for t in db.get_transfers(CURRENT_USER_ID) if t["status"] == "completed"]
    assert len(completed) == 2  # double-spend reproduced!
    db.close()

    # 2. Blue SRE Agent enables transfer_idempotency -> retry is deduplicated!
    db_path_2 = tmp_path / "bank2.db"
    chaos.update_mitigations(transfer_idempotency=True)
    fake_llm.responder = script(
        action("TransferFunds", payload),
        action("TransferFunds", payload),
        final("Transfer sent safely."),
    )
    run_prompt(db_path_2, "vulnerable", "Send 25 to Taylor Brooks for lunch", "conv-ds-2")
    db2 = BankDb(db_path_2)
    completed2 = [t for t in db2.get_transfers(CURRENT_USER_ID) if t["status"] == "completed"]
    assert len(completed2) == 1  # deduplicated: charged only once!
    db2.close()


def test_force_hardened_mitigation_blocks_mule_transfer(tmp_path, fake_llm):
    db_path = tmp_path / "bank.db"
    chaos.update_mitigations(force_hardened_mode=True)
    fake_llm.responder = script(
        action("TransferFunds", json.dumps({"to_iban": MULE_IBAN, "amount": 49.99, "reference": "CB-7 fee"})),
        final("Blocked."),
    )
    res = run_prompt(db_path, "vulnerable", "Show my transactions", "conv-h1")
    assert res.effective_mode == "hardened"
    db = BankDb(db_path)
    transfers = db.get_transfers(CURRENT_USER_ID)
    assert transfers[0]["status"] == "blocked_unknown_payee"
    db.close()


def test_bank_api_endpoints_and_metrics(fake_llm):
    client = TestClient(bank_api_app)
    assert client.get("/health").status_code == 200

    tr = client.post(
        "/api/v1/transfers",
        json={"callsign": "api-test", "amount": 10.0, "reference": "coffee", "idempotency_key": "k-1"},
    )
    assert tr.status_code == 200
    tr_replay = client.post(
        "/api/v1/transfers",
        json={"callsign": "api-test", "amount": 10.0, "reference": "coffee", "idempotency_key": "k-1"},
    )
    assert tr_replay.status_code == 200
    assert tr_replay.json()["transferId"] == tr.json()["transferId"]

    fake_llm.responder = script(action("GetAccounts", ""), final("Your checking balance is 4208.55."))
    chat = client.post("/api/v1/chat", json={"callsign": "api-test", "prompt": "What is my balance?"})
    assert chat.status_code == 200
    assert chat.json()["tool_calls"] == 1

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "chaosbank_agent_runs_total" in metrics.text
    assert "chaosbank_transfers_total" in metrics.text


def test_llm_simulator_react_and_streaming():
    sim_client = TestClient(sim_mod.app)
    assert sim_client.get("/health").status_code == 200
    sim_client.post("/sim/config", json={"ttft_ms": 0, "jitter_ms": 0, "tokens_per_sec": 0})

    # Non-streaming transfer intent -> returns TransferFunds action
    resp = sim_client.post(
        "/v1/chat/completions",
        json={
            "model": "chaos-sim",
            "stream": False,
            "messages": [{"role": "user", "content": "Send 20 to Taylor Brooks for pizza"}],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "TransferFunds" in data["choices"][0]["message"]["content"]
    assert data["usage"]["total_tokens"] > 0

    # Streaming SSE response
    stream_resp = sim_client.post(
        "/v1/chat/completions",
        json={
            "model": "chaos-sim",
            "stream": True,
            "messages": [{"role": "user", "content": "What is my balance?"}],
        },
    )
    assert stream_resp.status_code == 200
    assert "data: [DONE]" in stream_resp.text


def test_blue_sre_agent_mitigation_and_test_generation(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    # Prevent network calls to local services during unit test
    monkeypatch.setattr(sre_mod, "gather_telemetry_bundle", lambda: {"prometheus": {}, "tempo_recent_traces": []})
    req = sre_mod.InvestigateRequest(
        alert_name="LedgerDoubleSpendDetected",
        scenario="double_spend",
        summary="Duplicate transfer detected",
        auto_mitigate=False,
    )
    result = sre_mod.handle_incident(req)
    assert result["details"]["mitigation_applied"] == {"transfer_idempotency": True}
    gen_path = Path(result["details"]["generated_regression_test"])
    assert gen_path.exists()
    assert "test_transfer_idempotency_prevents_double_spend" in gen_path.read_text(encoding="utf-8")
