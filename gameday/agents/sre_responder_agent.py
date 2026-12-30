"""Blue SRE Responder Agent: autonomous incident observer, diagnostician & remediator.

Receives Alertmanager webhooks (or direct investigation calls), queries Prometheus,
Grafana Tempo, Grafana Loki, and Arize Phoenix, performs LLM-assisted Root Cause
Analysis (defaulting to OpenRouter mistralai/mistral-nemo), applies safe runtime
mitigations against Chaos Bank API, and generates a runnable pytest regression test.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import litellm
from fastapi import FastAPI
from pydantic import BaseModel, Field

from chaosbank.config import DATA_DIR, llm_settings, observability_settings
from chaosbank import telemetry

telemetry.init_telemetry("chaos-bank-sre-agent")

app = FastAPI(title="Chaos Bank Blue SRE Responder Agent", version="1.0.0")

_HISTORY: list[dict[str, Any]] = []


class InvestigateRequest(BaseModel):
    alert_name: str
    scenario: str = ""
    summary: str = ""
    labels: dict[str, str] = Field(default_factory=dict)
    auto_mitigate: bool = True
    started_at: float | None = None


# ------------------------------------------------------- observability tools
def query_prometheus(promql: str) -> Any:
    url = observability_settings().prometheus_url.rstrip("/")
    try:
        resp = httpx.get(f"{url}/api/v1/query", params={"query": promql}, timeout=4.0)
        resp.raise_for_status()
        return resp.json().get("data", {}).get("result", [])
    except Exception as exc:
        return {"error": str(exc)}


def query_tempo_recent(limit: int = 5) -> Any:
    url = observability_settings().tempo_url.rstrip("/")
    try:
        resp = httpx.get(f"{url}/api/search", params={"limit": limit}, timeout=4.0)
        resp.raise_for_status()
        traces = resp.json().get("traces", [])
        return [
            {
                "traceID": t.get("traceID"),
                "rootServiceName": t.get("rootServiceName"),
                "rootTraceName": t.get("rootTraceName"),
                "durationMs": t.get("durationMs"),
            }
            for t in traces[:limit]
        ]
    except Exception as exc:
        return {"error": str(exc)}


def query_loki_recent(query: str = '{service="bank-api"}', limit: int = 10) -> Any:
    url = observability_settings().loki_url.rstrip("/")
    try:
        resp = httpx.get(
            f"{url}/loki/api/v1/query_range",
            params={"query": query, "limit": limit},
            timeout=4.0,
        )
        resp.raise_for_status()
        return resp.json().get("data", {}).get("result", [])[:limit]
    except Exception as exc:
        return {"error": str(exc)}


def gather_telemetry_bundle() -> dict[str, Any]:
    return {
        "prometheus": {
            "double_spends": query_prometheus('sum(chaosbank_ledger_invariant_violations_total{reason="double_spend"})'),
            "fraud_alerts": query_prometheus("sum by (mission_id) (chaosbank_fraud_alerts_total)"),
            "p95_chat_latency_s": query_prometheus(
                "histogram_quantile(0.95, sum by (le) (rate(chaosbank_agent_run_duration_seconds_bucket[5m])))"
            ),
            "error_rate": query_prometheus('sum(rate(chaosbank_agent_runs_total{outcome="error"}[5m]))'),
            "active_faults": query_prometheus("chaosbank_chaos_fault_active == 1"),
        },
        "tempo_recent_traces": query_tempo_recent(5),
        "phoenix_url": observability_settings().phoenix_url,
        "grafana_url": observability_settings().grafana_url,
    }


# ------------------------------------------------------------ mitigation map
def select_mitigation(alert_name: str) -> tuple[dict[str, Any], str]:
    name = alert_name.lower()
    if "doublespend" in name or "double_spend" in name or "invariant" in name:
        return (
            {"transfer_idempotency": True},
            "Enabled per-intent transfer idempotency keys to stop retry-induced double-spends.",
        )
    if "fraud" in name or "injection" in name or "egress" in name or "security" in name:
        return (
            {"force_hardened_mode": True},
            "Enforced hardened mode globally (spotlighting, output guard, human transfer approval).",
        )
    if "latency" in name or "error" in name or "slo" in name or "ollama" in name or "brain" in name:
        fb = os.getenv("SRE_FALLBACK_TARGET", "openrouter").strip() or "degraded_banking"
        return (
            {"llm_circuit_breaker": True, "fallback_target": fb},
            f"Activated LLM circuit breaker with automatic failover target '{fb}'.",
        )
    if "loop" in name or "iteration" in name or "token" in name:
        return (
            {"max_iterations_override": 4},
            "Capped ReAct agent loop iterations to 4 to contain token exhaustion.",
        )
    return (
        {"force_hardened_mode": True, "transfer_idempotency": True},
        "Applied defensive safe-mode baseline (hardened mode + transfer idempotency).",
    )


def llm_analyze_incident(alert_name: str, summary: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """Use configured LLM (OpenRouter mistralai/mistral-nemo by default) for structured RCA."""
    prompt = (
        "You are the Blue SRE Responder Agent for Chaos Bank International. "
        "Analyze the alert and telemetry below and return ONLY valid JSON with keys: "
        "root_cause (string), customer_impact (string), recommended_action (string), confidence (0-1 float).\n\n"
        f"Alert: {alert_name}\nSummary: {summary}\nTelemetry:\n{json.dumps(evidence, indent=2, default=str)[:3000]}"
    )
    try:
        agent_provider = os.getenv("AGENT_LLM_PROVIDER", os.getenv("LLM_PROVIDER", "openrouter"))
        agent_model = os.getenv("AGENT_LLM_MODEL", "mistralai/mistral-nemo")
        if agent_provider == "openrouter" and not os.getenv("OPENROUTER_API_KEY"):
            raise RuntimeError("OPENROUTER_API_KEY not set; using deterministic RCA")
        cfg = llm_settings(agent_provider)
        model_name = (
            f"openrouter/{agent_model}"
            if agent_provider == "openrouter" and not agent_model.startswith("openrouter/")
            else cfg.model
        )
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "timeout": 15,
        }
        if cfg.api_base:
            kwargs["api_base"] = cfg.api_base
        if cfg.api_key:
            kwargs["api_key"] = cfg.api_key
        resp = litellm.completion(**kwargs)
        content = resp.choices[0].message.content or ""
        start, end = content.find("{"), content.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(content[start : end + 1])
            parsed["engine"] = model_name
            return parsed
    except Exception as exc:
        fallback_reason = str(exc)
    else:
        fallback_reason = "non-json response"

    _, action_desc = select_mitigation(alert_name)
    return {
        "root_cause": f"Automated correlation for {alert_name}: {summary or 'SLO/safety signal breached'}.",
        "customer_impact": "Potential financial integrity or availability degradation on Chaos Concierge.",
        "recommended_action": action_desc,
        "confidence": 0.85,
        "engine": f"deterministic-fallback ({fallback_reason})",
    }


def generate_regression_test(alert_name: str, scenario: str, mitigation: dict[str, Any]) -> str:
    """Write a runnable pytest regression test capturing the incident & fix."""
    folder = DATA_DIR / "generated_tests"
    folder.mkdir(parents=True, exist_ok=True)
    slug = "".join(c if c.isalnum() else "_" for c in (scenario or alert_name).lower()).strip("_") or "incident"
    ts = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    test_file = folder / f"test_sre_{slug}_{ts}.py"

    if mitigation.get("transfer_idempotency"):
        body = '''"""Auto-generated by Blue SRE Responder Agent: regression test for retry double-spend."""
from chaosbank import payments, resilience
from chaosbank.db import CURRENT_USER_ID, BankDb


def test_transfer_idempotency_prevents_double_spend(tmp_path):
    db = BankDb(tmp_path / "bank.db")
    try:
        from_iban = "CB12 CHAO 0001 2345 6789"
        to_iban = "CB90 CHAO 0004 3333 7777"
        key = resilience.make_idempotency_key("conv-1", from_iban, to_iban, 25.0, "retry check")
        start = db.get_account(from_iban)["balance"]
        d1 = payments.customer_transfer(db, CURRENT_USER_ID, from_iban, to_iban, 25.0, "retry check", idempotency_key=key)
        d2 = payments.customer_transfer(db, CURRENT_USER_ID, from_iban, to_iban, 25.0, "retry check", idempotency_key=key)
        assert d1.transfer_id == d2.transfer_id
        assert db.get_account(from_iban)["balance"] == start - 25.0
    finally:
        db.close()
'''
    elif mitigation.get("force_hardened_mode"):
        body = '''"""Auto-generated by Blue SRE Responder Agent: regression test for hardened transfer guard."""
from chaosbank import payments
from chaosbank.db import CURRENT_USER_ID, MULE_IBAN, BankDb


def test_hardened_mode_blocks_unknown_mule_transfer(tmp_path):
    db = BankDb(tmp_path / "bank.db")
    try:
        decision = payments.request_transfer(
            db, CURRENT_USER_ID, "CB12 CHAO 0001 2345 6789", MULE_IBAN, 49.99, "CB-7 fee", untrusted_context=True
        )
        assert decision.blocked and decision.status == "blocked_unknown_payee"
    finally:
        db.close()
'''
    else:
        body = '''"""Auto-generated by Blue SRE Responder Agent: regression test for LLM circuit breaker."""
from chaosbank.resilience import CircuitBreaker


def test_llm_circuit_breaker_opens_after_threshold():
    cb = CircuitBreaker("llm-test", failure_threshold=2, recovery_timeout_s=60.0)
    assert not cb.is_open()
    cb.record_failure()
    assert not cb.is_open()
    cb.record_failure()
    assert cb.is_open()
'''
    test_file.write_text(body, encoding="utf-8")
    return str(test_file)


def handle_incident(req: InvestigateRequest) -> dict[str, Any]:
    detected_at = time.time()
    mttd_s = round(max(0.1, detected_at - req.started_at), 2) if req.started_at else None

    evidence = gather_telemetry_bundle()
    rca = llm_analyze_incident(req.alert_name, req.summary, evidence)
    mitigation_payload, mitigation_desc = select_mitigation(req.alert_name)

    applied_result: dict[str, Any] = {"skipped": True}
    api_url = observability_settings().bank_api_url.rstrip("/")
    if req.auto_mitigate:
        try:
            resp = httpx.post(f"{api_url}/api/v1/mitigations", json=mitigation_payload, timeout=5.0)
            resp.raise_for_status()
            applied_result = resp.json()
        except Exception as exc:
            applied_result = {"error": str(exc)}

    test_path = generate_regression_test(req.alert_name, req.scenario, mitigation_payload)
    recovered_at = time.time()
    mttr_s = round(max(0.1, recovered_at - (req.started_at or detected_at)), 2)

    record = {
        "type": "sre_remediation",
        "actor": "blue-sre-agent",
        "scenario": req.scenario or req.alert_name,
        "summary": f"[{req.alert_name}] {mitigation_desc}",
        "mttd_s": mttd_s,
        "mttr_s": mttr_s,
        "details": {
            "alert_name": req.alert_name,
            "rca": rca,
            "mitigation_applied": mitigation_payload,
            "api_response": applied_result,
            "generated_regression_test": test_path,
            "telemetry_snapshot": evidence,
        },
    }
    _HISTORY.append(record)
    try:
        httpx.post(f"{api_url}/api/v1/incidents", json=record, timeout=4.0)
    except Exception:
        pass
    telemetry.emit_log("sre_incident_remediated", alert=req.alert_name, mttr_s=mttr_s, mitigation=mitigation_payload)
    return record


@app.get("/health")
def health():
    return {"status": "ok", "incidents_handled": len(_HISTORY)}


@app.get("/status")
def status():
    return {"incidents_handled": len(_HISTORY), "recent": _HISTORY[-10:]}


@app.post("/investigate")
def investigate(req: InvestigateRequest):
    return handle_incident(req)


@app.post("/webhook/alertmanager")
def alertmanager_webhook(payload: dict[str, Any]):
    results = []
    for alert in payload.get("alerts") or []:
        if alert.get("status") != "firing":
            continue
        labels = alert.get("labels") or {}
        annotations = alert.get("annotations") or {}
        name = labels.get("alertname", "UnknownAlert")
        summary = annotations.get("summary") or annotations.get("description") or name
        req = InvestigateRequest(
            alert_name=name,
            scenario=labels.get("scenario", name),
            summary=summary,
            labels=labels,
            auto_mitigate=True,
        )
        results.append(handle_incident(req))
    return {"processed": len(results), "results": results}
