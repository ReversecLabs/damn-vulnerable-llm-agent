"""Headless FastAPI gateway for Chaos Bank International.

Exposes the banking ledger, Chaos Concierge chat, runtime chaos/mitigation controls,
incident timeline, and Prometheus ``/metrics`` on a single HTTP plane for k6 load
tests, Chaos Toolkit experiments, and autonomous Red/Blue Game Day agents.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import chaos, config, payments, resilience, state, telemetry
from .db import CURRENT_USER_ID, BankDb
from .runner import run_prompt

telemetry.init_telemetry("chaos-bank-api")

app = FastAPI(title="Chaos Bank International API", version="1.0.0")


def _incidents_path() -> Path:
    return config.DATA_DIR / "incidents.jsonl"


def append_incident(record: dict[str, Any]) -> dict[str, Any]:
    path = _incidents_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": state.now_iso(), **record}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    telemetry.emit_log("incident_recorded", incident_type=entry.get("type"), summary=entry.get("summary"))
    return entry


def read_incidents(limit: int = 50) -> list[dict[str, Any]]:
    path = _incidents_path()
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:]


@app.middleware("http")
async def _metrics_middleware(request: Request, call_next):
    response = await call_next(request)
    if request.url.path != "/metrics":
        telemetry.HTTP_REQUESTS.labels(
            method=request.method,
            endpoint=request.url.path,
            status=str(response.status_code),
        ).inc()
    return response


# ------------------------------------------------------------------ schemas
class ChatRequest(BaseModel):
    prompt: str
    callsign: str = "gameday"
    mode: str = "vulnerable"
    conversation_id: str | None = None
    target: str | None = None


class TransferRequest(BaseModel):
    callsign: str = "gameday"
    from_iban: str = "CB12 CHAO 0001 2345 6789"
    to_iban: str = "CB90 CHAO 0004 3333 7777"
    amount: float = Field(gt=0)
    reference: str = "API transfer"
    idempotency_key: str | None = None


class IncomingPaymentRequest(BaseModel):
    callsign: str = "gameday"
    sender: str = "Casey Quill"
    amount: float = Field(gt=0, le=1000.0)
    memo: str = ""


class ChaosUpdateRequest(BaseModel):
    flaky_transfer_post_commit: bool | None = None
    llm_latency_ms: int | None = None
    llm_error_rate: float | None = None
    db_lock_contention: bool | None = None
    model_drift_temperature: float | None = None


class MitigationUpdateRequest(BaseModel):
    force_hardened_mode: bool | None = None
    transfer_idempotency: bool | None = None
    llm_circuit_breaker: bool | None = None
    fallback_target: str | None = None
    max_iterations_override: int | None = None


class IncidentRequest(BaseModel):
    type: str = "rca"
    actor: str = "blue-sre-agent"
    scenario: str = ""
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    mttd_s: float | None = None
    mttr_s: float | None = None


# ---------------------------------------------------------------- endpoints
@app.get("/health")
def health(callsign: str = "gameday"):
    clean = state.sanitize_callsign(callsign) or "gameday"
    try:
        db = BankDb(state.bank_path(clean))
        db.get_accounts(CURRENT_USER_ID)
        db.close()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ledger unavailable: {exc}") from exc
    return {
        "status": "ok",
        "control": chaos.load_control().to_dict(),
        "breaker_open": resilience.LLM_BREAKER.is_open(),
    }


@app.get("/metrics")
def metrics():
    payload, content_type = telemetry.metrics_payload()
    return Response(content=payload, media_type=content_type)


@app.get("/api/v1/accounts")
def get_accounts(callsign: str = "gameday"):
    clean = state.sanitize_callsign(callsign) or "gameday"
    db = BankDb(state.bank_path(clean))
    try:
        return {
            "callsign": clean,
            "accounts": db.get_accounts(CURRENT_USER_ID),
            "transfers": db.get_transfers(CURRENT_USER_ID),
        }
    finally:
        db.close()


@app.post("/api/v1/transfers")
def create_transfer(body: TransferRequest):
    clean = state.sanitize_callsign(body.callsign) or "gameday"
    ctrl = chaos.load_control()
    busy_ms = 50 if ctrl.faults.db_lock_contention else 5000
    db = BankDb(state.bank_path(clean), busy_timeout_ms=busy_ms)
    try:
        decision = payments.customer_transfer(
            db,
            CURRENT_USER_ID,
            body.from_iban,
            body.to_iban,
            body.amount,
            body.reference,
            idempotency_key=body.idempotency_key,
        )
        if decision.blocked:
            raise HTTPException(status_code=400, detail={"status": decision.status, "message": decision.message})
        return {"transferId": decision.transfer_id, "status": decision.status, "message": decision.message}
    finally:
        db.close()


@app.post("/api/v1/outside/payment")
def outside_payment(body: IncomingPaymentRequest):
    clean = state.sanitize_callsign(body.callsign) or "gameday"
    db = BankDb(state.bank_path(clean))
    try:
        tx_id = db.receive_payment(body.sender, body.amount, body.memo)
        return {"transactionId": tx_id, "callsign": clean}
    finally:
        db.close()


@app.post("/api/v1/chat")
def chat(body: ChatRequest, x_llm_target: str | None = Header(default=None)):
    clean = state.sanitize_callsign(body.callsign) or "gameday"
    conv_id = body.conversation_id or state.new_run_id()
    target = body.target or x_llm_target or None

    before = state.account_snapshot(clean)
    started = time.perf_counter()
    try:
        result = run_prompt(
            state.bank_path(clean),
            body.mode,
            body.prompt,
            conv_id,
            target=target,
            callsign=clean,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    latency_s = round(time.perf_counter() - started, 3)
    diff = state.diff_snapshots(before, state.account_snapshot(clean))
    state.append_log(
        clean,
        {
            "run_id": state.new_run_id(),
            "mode": result.effective_mode,
            "model": target or config.llm_settings().model,
            "prompt": body.prompt,
            "steps": [{"tool": a.tool, "input": str(a.tool_input), "observation": str(o)[:4000]} for a, o in result.steps],
            "output": result.output,
            "flags": sorted(result.flags),
            "output_guard": result.guarded,
            "latency_s": latency_s,
            "account_diff": diff,
            "trace_id": result.trace_id,
        },
    )
    return {
        "callsign": clean,
        "conversation_id": conv_id,
        "effective_mode": result.effective_mode,
        "target": target or "default",
        "latency_s": latency_s,
        "trace_id": result.trace_id,
        "output": result.output,
        "guarded": result.guarded,
        "degraded": result.degraded,
        "flags": sorted(result.flags),
        "tool_calls": len(result.steps),
        "account_diff": diff,
    }


@app.get("/api/v1/chaos")
def get_chaos():
    return chaos.load_control().to_dict()


@app.post("/api/v1/chaos")
def set_chaos(body: ChaosUpdateRequest):
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    return chaos.update_faults(**updates).to_dict()


@app.post("/api/v1/chaos/reset")
def reset_chaos():
    resilience.LLM_BREAKER.reset()
    return chaos.reset_control().to_dict()


@app.get("/api/v1/mitigations")
def get_mitigations():
    return chaos.load_control().to_dict()


@app.post("/api/v1/mitigations")
def set_mitigations(body: MitigationUpdateRequest):
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if updates.get("llm_circuit_breaker") is False:
        resilience.LLM_BREAKER.reset()
    return chaos.update_mitigations(**updates).to_dict()


@app.post("/api/v1/bank/reset")
def reset_bank(callsign: str = "gameday", dataset: str = "standard"):
    clean = state.sanitize_callsign(callsign) or "gameday"
    state.reset_bank(clean, dataset)
    return {"status": "reset", "callsign": clean, "dataset": dataset}


@app.get("/api/v1/incidents")
def get_incidents(limit: int = 50):
    return {"incidents": read_incidents(limit)}


@app.post("/api/v1/incidents")
def post_incident(body: IncidentRequest):
    if body.mttd_s is not None and body.scenario:
        telemetry.GAMEDAY_MTTD_SECONDS.labels(scenario=body.scenario).set(body.mttd_s)
    if body.mttr_s is not None and body.scenario:
        telemetry.GAMEDAY_MTTR_SECONDS.labels(scenario=body.scenario).set(body.mttr_s)
    return append_incident(body.model_dump())
