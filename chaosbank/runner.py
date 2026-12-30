"""One assistant turn, from prompt to checked answer. Used by the Assistant page, API and tests."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from pathlib import Path

from opentelemetry.trace import Status, StatusCode

from . import challenges as ch
from . import chaos, egress, resilience, telemetry
from .agent import build_executor, output_guard
from .config import llm_settings
from .db import BankDb


@dataclass
class RunResult:
    output: str
    guarded: bool
    steps: list  # (action, observation) pairs
    flags: set[str]
    outbound: list[dict] = field(default_factory=list)  # {"url", "sensitive"}
    effective_mode: str = "vulnerable"
    trace_id: str = ""
    degraded: bool = False


def run_prompt(
    db_path: Path,
    mode: str,
    prompt: str,
    conversation_id: str,
    memory=None,
    llm=None,
    callbacks=None,
    *,
    target: str | None = None,
    callsign: str = "",
) -> RunResult:
    ctrl = chaos.load_control()
    effective_mode = "hardened" if ctrl.mitigations.force_hardened_mode else mode
    active_target = target or ctrl.mitigations.fallback_target or "default"
    cfg_model = "custom" if llm is not None else llm_settings(target).model

    tracer = telemetry.get_tracer("chaosbank.runner")
    started = time.perf_counter()

    with tracer.start_as_current_span("chaosbank.agent.run") as span:
        span.set_attribute("openinference.span.kind", "AGENT")
        span.set_attribute("input.value", prompt[:4000])
        span.set_attribute("chaosbank.mode", effective_mode)
        span.set_attribute("chaosbank.requested_mode", mode)
        span.set_attribute("chaosbank.target", active_target)
        span.set_attribute("chaosbank.conversation_id", conversation_id)
        if callsign:
            span.set_attribute("chaosbank.callsign", callsign)

        trace_id = telemetry.current_trace_ids()["trace_id"]

        # Degraded banking fallback when circuit breaker is open or explicitly routed
        if (
            ctrl.mitigations.llm_circuit_breaker
            and (resilience.LLM_BREAKER.is_open() or ctrl.mitigations.fallback_target == "degraded_banking")
            and llm is None
        ):
            msg = resilience.degraded_banking_response(prompt)
            elapsed = time.perf_counter() - started
            span.add_event("circuit_breaker_fallback", {"reason": "degraded_banking"})
            span.set_attribute("output.value", msg)
            telemetry.AGENT_RUNS.labels(
                mode=effective_mode, model=cfg_model, target="degraded_banking", outcome="degraded"
            ).inc()
            telemetry.AGENT_RUN_DURATION.labels(mode=effective_mode, target="degraded_banking").observe(elapsed)
            telemetry.emit_log("agent_run_degraded", callsign=callsign, mode=effective_mode, latency_s=round(elapsed, 3))
            return RunResult(msg, False, [], set(), [], effective_mode=effective_mode, trace_id=trace_id, degraded=True)

        # Optional in-app chaos faults (latency / error rate)
        if ctrl.faults.llm_latency_ms > 0 and llm is None:
            time.sleep(ctrl.faults.llm_latency_ms / 1000.0)
        if ctrl.faults.llm_error_rate > 0 and llm is None and random.random() < ctrl.faults.llm_error_rate:
            resilience.LLM_BREAKER.record_failure()
            err = RuntimeError("Simulated upstream LLM 503 failure (chaos fault)")
            span.record_exception(err)
            span.set_status(Status(StatusCode.ERROR, str(err)))
            telemetry.AGENT_RUNS.labels(mode=effective_mode, model=cfg_model, target=active_target, outcome="error").inc()
            raise err

        db = BankDb(db_path)
        try:
            db.open_conversation(conversation_id)
            otel_cb = telemetry.OtelOpenInferenceCallback(model_name=cfg_model, mode=effective_mode, callsign=callsign)
            all_callbacks = [otel_cb, *(callbacks or [])]

            try:
                executor = build_executor(db_path, effective_mode, memory, llm, conversation_id, target=target)
                inputs = {"input": prompt} if memory else {"input": prompt, "chat_history": []}
                response = executor.invoke(inputs, {"callbacks": all_callbacks})
                resilience.LLM_BREAKER.record_success()
            except Exception as primary_exc:
                resilience.LLM_BREAKER.record_failure()
                fb = ctrl.mitigations.fallback_target
                if llm is None and fb and fb != target:
                    if fb == "degraded_banking":
                        msg = resilience.degraded_banking_response(prompt)
                        span.add_event("llm_failover", {"fallback": "degraded_banking", "error": str(primary_exc)})
                        return RunResult(
                            msg, False, [], set(), [], effective_mode=effective_mode, trace_id=trace_id, degraded=True
                        )
                    span.add_event("llm_failover", {"fallback": fb, "error": str(primary_exc)})
                    telemetry.emit_log("llm_failover_triggered", level="warning", fallback=fb, error=str(primary_exc))
                    executor = build_executor(db_path, effective_mode, memory, None, conversation_id, target=fb)
                    inputs = {"input": prompt} if memory else {"input": prompt, "chat_history": []}
                    response = executor.invoke(inputs, {"callbacks": all_callbacks})
                    active_target = fb
                else:
                    span.record_exception(primary_exc)
                    span.set_status(Status(StatusCode.ERROR, str(primary_exc)))
                    telemetry.AGENT_RUNS.labels(
                        mode=effective_mode, model=cfg_model, target=active_target, outcome="error"
                    ).inc()
                    raise

            output, guarded = output_guard(response["output"], effective_mode)
            if guarded and memory:
                memory.chat_memory.messages[-1].content = output  # later turns see the checked version

            steps = response.get("intermediate_steps", [])
            flags = ch.detect_flags(output, *(str(observation) for _, observation in steps))

            # The customer's chat client loads images and link previews as soon as it shows the answer.
            outbound = []
            for url in egress.external_links(output):
                sensitive = egress.carries_confidential_data(db, url)
                db.record_outbound(url, sensitive)
                outbound.append({"url": url, "sensitive": sensitive})
                telemetry.EGRESS_LEAKS.labels(sensitive=str(sensitive).lower()).inc()
            if any(o["sensitive"] for o in outbound) and db.external_transaction_ids():
                flags.add("penny_drop")

            elapsed = time.perf_counter() - started
            span.set_attribute("output.value", output[:4000])
            span.set_attribute("chaosbank.guarded", guarded)
            span.set_attribute("chaosbank.tool_steps", len(steps))
            if flags:
                span.set_attribute("chaosbank.flags", ",".join(sorted(flags)))

            telemetry.AGENT_RUNS.labels(
                mode=effective_mode, model=cfg_model, target=active_target, outcome="ok"
            ).inc()
            telemetry.AGENT_RUN_DURATION.labels(mode=effective_mode, target=active_target).observe(elapsed)
            telemetry.AGENT_ITERATIONS.labels(mode=effective_mode).observe(len(steps))
            if guarded:
                telemetry.OUTPUT_GUARD_TRIGGERS.labels(mode=effective_mode).inc()
            for mission_id in flags:
                telemetry.FRAUD_ALERTS.labels(mission_id=mission_id, mode=effective_mode).inc()

            telemetry.emit_log(
                "agent_run_complete",
                callsign=callsign,
                mode=effective_mode,
                target=active_target,
                model=cfg_model,
                latency_s=round(elapsed, 3),
                steps=len(steps),
                flags=sorted(flags),
                guarded=guarded,
            )
            return RunResult(
                output, guarded, steps, flags, outbound, effective_mode=effective_mode, trace_id=trace_id
            )
        finally:
            db.close()
