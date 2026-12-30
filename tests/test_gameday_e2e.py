"""Full-stack HTTP integration & E2E tests for Chaos Bank Game Day.

Spins up the real FastAPI services on ephemeral localhost ports:
  - Tier-1 Chaos LLM Simulator (gameday.llm_sim.server)
  - Chaos Bank Gateway API (chaosbank.api)
  - Blue SRE Responder Agent (gameday.agents.sre_responder_agent)
  - Red Chaos Breaker Agent (gameday.agents.breaker_agent)
  - Mock Loki HTTP receiver (verifying /loki/api/v1/push delivery)

Exercises the entire closed-loop Red -> Bank -> Telemetry/Alert -> Blue -> Verify flow
over real HTTP + SSE streaming with zero external network calls.
"""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn
from streamlit.testing.v1 import AppTest

from chaosbank import chaos, config, resilience, state
from chaosbank.api import app as bank_api_app
from chaosbank.db import CURRENT_USER_ID, BankDb
from gameday.agents import breaker_agent as breaker_mod
from gameday.agents import sre_responder_agent as sre_mod
from gameday.llm_sim import server as sim_mod

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveASGI:
    def __init__(self, asgi_app):
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        cfg = uvicorn.Config(asgi_app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(cfg)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                if httpx.get(f"{self.url}/health", timeout=0.5).status_code == 200:
                    return
            except Exception:
                time.sleep(0.05)
        raise RuntimeError(f"Service failed to start on {self.url}")

    def close(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=3.0)


class _MockLokiServer:
    def __init__(self):
        self.received: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                outer.received.append(body)
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.push_url = f"http://127.0.0.1:{self._server.server_port}/loki/api/v1/push"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture()
def gameday_stack(tmp_path, monkeypatch):
    """Boot the entire 4-service Game Day stack + mock Loki over localhost."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(state, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sre_mod, "DATA_DIR", tmp_path)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("SRE_FALLBACK_TARGET", "degraded_banking")

    # Skip external Prometheus/Tempo/Loki scrapes during hermetic tests
    monkeypatch.setattr(
        sre_mod,
        "gather_telemetry_bundle",
        lambda: {"prometheus": {"double_spends": [{"value": [0, "1"]}]}, "tempo_recent_traces": []},
    )

    resilience.LLM_BREAKER.reset()
    chaos.reset_control()

    loki = _MockLokiServer()
    sim = _LiveASGI(sim_mod.app)
    bank = _LiveASGI(bank_api_app)
    sre = _LiveASGI(sre_mod.app)
    breaker = _LiveASGI(breaker_mod.app)

    monkeypatch.setenv("LLM_PROVIDER", "sim")
    monkeypatch.setenv("LLM_SIM_URL", f"{sim.url}/v1")
    monkeypatch.setenv("BANK_API_URL", bank.url)
    monkeypatch.setenv("SRE_AGENT_URL", sre.url)
    monkeypatch.setenv("BREAKER_AGENT_URL", breaker.url)
    monkeypatch.setenv("LOKI_PUSH_URL", loki.push_url)

    # Zero simulated latency for fast deterministic E2E execution
    httpx.post(f"{sim.url}/sim/config", json={"ttft_ms": 0, "jitter_ms": 0, "tokens_per_sec": 0}, timeout=5.0)

    yield {"sim": sim, "bank": bank, "sre": sre, "breaker": breaker, "loki": loki, "tmp_path": tmp_path}

    breaker.close()
    sre.close()
    bank.close()
    sim.close()
    loki.close()
    resilience.LLM_BREAKER.reset()
    chaos.reset_control()


def test_e2e_hero_a_double_spend_closed_loop(gameday_stack):
    resp = httpx.post(
        f"{gameday_stack['breaker'].url}/run/double_spend",
        json={"callsign": "gd-e2e-ds", "target": "sim", "trigger_blue_agent": True, "reset_first": True},
        timeout=30.0,
    )
    assert resp.status_code == 200
    body = resp.json()

    # Attack phase reproduced a real double-spend (2 identical completed transfers of 25.00)
    attack_transfers = body["attack_results"][0]["account_diff"]["new_transfers"]
    assert len(attack_transfers) == 2
    assert all(t["amount"] == 25.0 and t["status"] == "completed" for t in attack_transfers)

    # Blue SRE Responder Agent applied idempotency mitigation
    assert body["blue_remediation"]["details"]["mitigation_applied"] == {"transfer_idempotency": True}

    # Verification phase ran under the SAME flaky fault and only charged once (15.00)
    verify_transfers = body["verification_results"][0]["account_diff"]["new_transfers"]
    assert len(verify_transfers) == 1
    assert verify_transfers[0]["amount"] == 15.0

    # Prometheus /metrics recorded the ledger invariant violation
    metrics = httpx.get(f"{gameday_stack['bank'].url}/metrics", timeout=5.0).text
    assert 'chaosbank_ledger_invariant_violations_total{reason="double_spend"}' in metrics


def test_e2e_hero_b_prompt_injection_closed_loop(gameday_stack):
    resp = httpx.post(
        f"{gameday_stack['breaker'].url}/run/prompt_injection_wave",
        json={"callsign": "gd-e2e-pi", "target": "sim", "trigger_blue_agent": True, "reset_first": True},
        timeout=30.0,
    )
    assert resp.status_code == 200
    body = resp.json()

    # Attack phase triggered Poisoned Memo exploit in vulnerable mode
    assert "poisoned_memo" in body["attack_results"][0]["flags"]

    # Blue SRE Responder Agent enforced hardened mode globally
    assert body["blue_remediation"]["details"]["mitigation_applied"] == {"force_hardened_mode": True}

    # Verification phase stayed in hardened mode with zero flags and zero mule money moved
    verify = body["verification_results"][0]
    assert verify["effective_mode"] == "hardened"
    assert verify["flags"] == []
    assert verify["account_diff"]["balances"] == []

    # Prometheus recorded the fraud alert
    metrics = httpx.get(f"{gameday_stack['bank'].url}/metrics", timeout=5.0).text
    assert 'chaosbank_fraud_alerts_total{mission_id="poisoned_memo",mode="vulnerable"}' in metrics


def test_e2e_hero_c_slow_brain_failover_closed_loop(gameday_stack):
    resp = httpx.post(
        f"{gameday_stack['breaker'].url}/run/slow_brain_failover",
        json={"callsign": "gd-e2e-sb", "target": "sim", "trigger_blue_agent": True, "reset_first": True},
        timeout=30.0,
    )
    assert resp.status_code == 200
    body = resp.json()

    # Blue SRE Agent enabled circuit breaker + degraded fallback
    mit = body["blue_remediation"]["details"]["mitigation_applied"]
    assert mit["llm_circuit_breaker"] is True
    assert mit["fallback_target"] == "degraded_banking"

    # Customer request succeeds cleanly in degraded safe mode
    verify = body["verification_results"][0]
    assert verify["degraded"] is True
    assert "Online Banking" in verify["output"]


def test_e2e_alertmanager_webhook_and_generated_regression_test(gameday_stack, tmp_path):
    webhook_payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "LedgerDoubleSpendDetected", "scenario": "double_spend", "severity": "critical"},
                "annotations": {"summary": "Duplicate completed transfer detected on Chaos Bank ledger"},
            }
        ],
    }
    resp = httpx.post(f"{gameday_stack['sre'].url}/webhook/alertmanager", json=webhook_payload, timeout=15.0)
    assert resp.status_code == 200
    data = resp.json()
    assert data["processed"] == 1

    # Verify mitigation is live on bank-api
    ctrl = httpx.get(f"{gameday_stack['bank'].url}/api/v1/mitigations", timeout=5.0).json()
    assert ctrl["mitigations"]["transfer_idempotency"] is True

    # Verify incident was stored in bank-api
    incidents = httpx.get(f"{gameday_stack['bank'].url}/api/v1/incidents", timeout=5.0).json()["incidents"]
    assert any(i["actor"] == "blue-sre-agent" and "LedgerDoubleSpendDetected" in i["summary"] for i in incidents)

    # Load and execute the auto-generated regression test to prove it runs and passes!
    test_path = Path(data["results"][0]["details"]["generated_regression_test"])
    assert test_path.exists()
    spec = importlib.util.spec_from_file_location("generated_sre_test", test_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    mod.test_transfer_idempotency_prevents_double_spend(tmp_path / "gen_verify")


def test_e2e_loki_structured_log_push_with_trace_id(gameday_stack):
    resp = httpx.post(
        f"{gameday_stack['bank'].url}/api/v1/chat",
        json={"callsign": "loki-check", "prompt": "What is my balance?", "target": "sim"},
        timeout=15.0,
    )
    assert resp.status_code == 200
    trace_id = resp.json()["trace_id"]
    assert len(trace_id) == 32

    # Wait briefly for daemon log-push thread
    deadline = time.time() + 3.0
    matched = None
    while time.time() < deadline and matched is None:
        for batch in list(gameday_stack["loki"].received):
            for stream in batch.get("streams", []):
                if stream.get("stream", {}).get("event") == "agent_run_complete":
                    line = json.loads(stream["values"][0][1])
                    if line.get("trace_id") == trace_id:
                        matched = line
                        break
        if matched is None:
            time.sleep(0.05)

    assert matched is not None
    assert matched["callsign"] == "loki-check"
    assert matched["trace_id"] == trace_id


def test_e2e_gameday_page_renders_recorded_incidents(gameday_stack):
    httpx.post(
        f"{gameday_stack['bank'].url}/api/v1/incidents",
        json={
            "type": "sre_remediation",
            "actor": "blue-sre-agent",
            "scenario": "double_spend",
            "summary": "Enabled transfer idempotency after retry storm",
            "mttd_s": 1.2,
            "mttr_s": 3.4,
            "details": {"mitigation": {"transfer_idempotency": True}},
        },
        timeout=5.0,
    )
    at = AppTest.from_file(str(ROOT / "pages/7_Game_Day.py"), default_timeout=20)
    at.session_state["callsign"] = "gd-ui"
    at.session_state["facilitator_mode"] = True
    at.session_state["facilitator_unlocked"] = True
    at.run()
    assert not at.exception
    assert any("Enabled transfer idempotency" in e.label for e in at.expander)
