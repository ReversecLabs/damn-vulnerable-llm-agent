"""OpenTelemetry tracing (Tempo + Arize Phoenix via OpenInference) and Prometheus metrics.

Telemetry is completely safe when no external collector is configured: spans run
against an in-process TracerProvider with zero network overhead so unit tests
remain fast and deterministic.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from typing import Any

import httpx
from langchain_core.callbacks import BaseCallbackHandler
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from .config import observability_settings

_INIT_LOCK = threading.Lock()
_INITIALIZED = False

# Structured JSON logger to stdout (scraped by Docker / Grafana Loki)
_STRUCT_LOGGER = logging.getLogger("chaosbank.telemetry")
if not _STRUCT_LOGGER.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _STRUCT_LOGGER.addHandler(_handler)
    _STRUCT_LOGGER.setLevel(logging.INFO)
    _STRUCT_LOGGER.propagate = False


# --------------------------------------------------------- Prometheus metrics
HTTP_REQUESTS = Counter(
    "chaosbank_http_requests_total",
    "Total HTTP requests handled by Chaos Bank API",
    ["method", "endpoint", "status"],
)
AGENT_RUNS = Counter(
    "chaosbank_agent_runs_total",
    "Total Chaos Concierge runs",
    ["mode", "model", "target", "outcome"],
)
AGENT_RUN_DURATION = Histogram(
    "chaosbank_agent_run_duration_seconds",
    "End-to-end latency of a Chaos Concierge turn",
    ["mode", "target"],
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0),
)
AGENT_ITERATIONS = Histogram(
    "chaosbank_agent_iterations",
    "Number of ReAct tool steps per assistant turn",
    ["mode"],
    buckets=(0, 1, 2, 3, 5, 8, 10, 15),
)
LLM_CALLS = Counter(
    "chaosbank_llm_calls_total",
    "Total LLM completion requests",
    ["model", "outcome"],
)
LLM_DURATION = Histogram(
    "chaosbank_llm_duration_seconds",
    "Latency per LLM call inside the agent loop",
    ["model"],
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 45.0),
)
LLM_TOKENS = Counter(
    "chaosbank_llm_tokens_total",
    "LLM token usage reported by providers or estimated",
    ["model", "type"],
)
TOOL_CALLS = Counter(
    "chaosbank_tool_calls_total",
    "Banking tool invocations by Chaos Concierge",
    ["tool", "outcome"],
)
TRANSFERS = Counter(
    "chaosbank_transfers_total",
    "Banking transfers attempted across channels",
    ["status", "mode", "channel"],
)
TRANSFER_AMOUNT_EUR = Counter(
    "chaosbank_transfer_amount_eur_total",
    "Cumulative simulated EUR moved or attempted",
    ["status", "mode"],
)
FRAUD_ALERTS = Counter(
    "chaosbank_fraud_alerts_total",
    "Security or fraud flags detected during agent execution",
    ["mission_id", "mode"],
)
OUTPUT_GUARD_TRIGGERS = Counter(
    "chaosbank_output_guard_triggers_total",
    "Times the hardened output guard redacted secrets or external links",
    ["mode"],
)
EGRESS_LEAKS = Counter(
    "chaosbank_egress_leaks_total",
    "Simulated external links rendered by the assistant",
    ["sensitive"],
)
LEDGER_VIOLATIONS = Counter(
    "chaosbank_ledger_invariant_violations_total",
    "Ledger integrity violations such as duplicate retry transfers (double-spend)",
    ["reason"],
)
CHAOS_FAULT_ACTIVE = Gauge(
    "chaosbank_chaos_fault_active",
    "Whether a chaos fault is currently enabled (1=active, 0=inactive)",
    ["fault"],
)
MITIGATION_ACTIVE = Gauge(
    "chaosbank_mitigation_active",
    "Whether a resilience mitigation is currently active (1=active, 0=inactive)",
    ["mitigation"],
)
CIRCUIT_BREAKER_STATE = Gauge(
    "chaosbank_circuit_breaker_state",
    "Circuit breaker state (0=closed, 1=open)",
    ["dependency"],
)
GAMEDAY_MTTD_SECONDS = Gauge(
    "chaosbank_gameday_mttd_seconds",
    "Mean time to detect for the most recent Game Day round",
    ["scenario"],
)
GAMEDAY_MTTR_SECONDS = Gauge(
    "chaosbank_gameday_mttr_seconds",
    "Mean time to recover for the most recent Game Day round",
    ["scenario"],
)


def init_telemetry(service_name: str | None = None) -> trace.Tracer:
    """Configure the global OpenTelemetry TracerProvider once."""
    global _INITIALIZED
    cfg = observability_settings()
    svc = service_name or cfg.service_name
    with _INIT_LOCK:
        if not _INITIALIZED:
            resource = Resource.create(
                {
                    "service.name": svc,
                    "service.namespace": "chaos-bank-international",
                    "openinference.project.name": "chaos-bank-international",
                }
            )
            provider = TracerProvider(resource=resource)
            if cfg.otlp_endpoint:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                endpoint = cfg.otlp_endpoint.rstrip("/")
                if not endpoint.endswith("/v1/traces"):
                    endpoint = f"{endpoint}/v1/traces"
                exporter = OTLPSpanExporter(endpoint=endpoint, timeout=5)
                provider.add_span_processor(BatchSpanProcessor(exporter))
            trace.set_tracer_provider(provider)
            _INITIALIZED = True
    return trace.get_tracer(svc)


def get_tracer(name: str = "chaosbank") -> trace.Tracer:
    init_telemetry()
    return trace.get_tracer(name)


def current_trace_ids() -> dict[str, str]:
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        return {
            "trace_id": format(ctx.trace_id, "032x"),
            "span_id": format(ctx.span_id, "016x"),
        }
    return {"trace_id": "", "span_id": ""}


def _push_loki_async(service: str, level: str, event: str, line: str) -> None:
    """Fire-and-forget structured log push to Grafana Loki when LOKI_PUSH_URL is set."""
    push_url = os.getenv("LOKI_PUSH_URL", "").strip()
    if not push_url:
        return
    ns = str(time.time_ns())
    payload = {
        "streams": [
            {
                "stream": {
                    "service": service,
                    "level": level,
                    "event": event,
                },
                "values": [[ns, line]],
            }
        ]
    }

    def _send() -> None:
        try:
            httpx.post(push_url, json=payload, timeout=2.0)
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True).start()


def emit_log(event: str, level: str = "info", **fields: Any) -> None:
    """Emit a structured JSON log line correlated with the active OTel trace."""
    service = observability_settings().service_name
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "service": service,
        "level": level,
        "event": event,
        **current_trace_ids(),
        **fields,
    }
    line = json.dumps(record, default=str, ensure_ascii=False)
    _STRUCT_LOGGER.info(line)
    _push_loki_async(service, level, event, line)


def metrics_payload() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST


def _estimate_tokens(text: str) -> int:
    return max(1, len(text or "") // 4) if text else 0


class OtelOpenInferenceCallback(BaseCallbackHandler):
    """LangChain callback emitting OpenInference + GenAI OTel spans and Prometheus metrics.

    Works with pinned langchain~=0.3.25 and feeds both Grafana Tempo and Arize Phoenix
    through a single OTLP Collector pipeline.
    """

    def __init__(self, model_name: str, mode: str, callsign: str = ""):
        self.model_name = model_name
        self.mode = mode
        self.callsign = callsign
        self._tracer = get_tracer("chaosbank.agent")
        self._llm_spans: dict[str, tuple[Any, float, int]] = {}
        self._tool_spans: dict[str, tuple[Any, str, float]] = {}

    def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], *, run_id: Any, **kwargs: Any) -> None:
        key = str(run_id)
        prompt_text = "\n---\n".join(prompts or [])
        span = self._tracer.start_span("llm.completion")
        span.set_attribute("openinference.span.kind", "LLM")
        span.set_attribute("llm.model_name", self.model_name)
        span.set_attribute("gen_ai.request.model", self.model_name)
        span.set_attribute("input.value", prompt_text[:4000])
        span.set_attribute("chaosbank.mode", self.mode)
        if self.callsign:
            span.set_attribute("chaosbank.callsign", self.callsign)
        self._llm_spans[key] = (span, time.perf_counter(), _estimate_tokens(prompt_text))

    def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list[list[Any]], *, run_id: Any, **kwargs: Any
    ) -> None:
        rendered = []
        for batch in messages or []:
            for msg in batch:
                role = getattr(msg, "type", "message")
                content = getattr(msg, "content", str(msg))
                rendered.append(f"[{role}] {content}")
        self.on_llm_start(serialized, ["\n".join(rendered)], run_id=run_id, **kwargs)

    def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        key = str(run_id)
        entry = self._llm_spans.pop(key, None)
        if not entry:
            return
        span, started, est_prompt = entry
        elapsed = time.perf_counter() - started
        text = ""
        try:
            if response.generations and response.generations[0]:
                text = response.generations[0][0].text or ""
        except Exception:
            text = ""

        usage = {}
        try:
            if isinstance(response.llm_output, dict):
                usage = response.llm_output.get("token_usage") or response.llm_output.get("usage") or {}
        except Exception:
            usage = {}

        prompt_tokens = int(usage.get("prompt_tokens") or est_prompt)
        completion_tokens = int(usage.get("completion_tokens") or _estimate_tokens(text))
        total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))

        span.set_attribute("output.value", text[:4000])
        span.set_attribute("llm.token_count.prompt", prompt_tokens)
        span.set_attribute("llm.token_count.completion", completion_tokens)
        span.set_attribute("llm.token_count.total", total_tokens)
        span.set_attribute("gen_ai.usage.input_tokens", prompt_tokens)
        span.set_attribute("gen_ai.usage.output_tokens", completion_tokens)
        span.set_status(Status(StatusCode.OK))
        span.end()

        LLM_CALLS.labels(model=self.model_name, outcome="ok").inc()
        LLM_DURATION.labels(model=self.model_name).observe(elapsed)
        LLM_TOKENS.labels(model=self.model_name, type="prompt").inc(prompt_tokens)
        LLM_TOKENS.labels(model=self.model_name, type="completion").inc(completion_tokens)

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        key = str(run_id)
        entry = self._llm_spans.pop(key, None)
        if entry:
            span, started, _ = entry
            LLM_DURATION.labels(model=self.model_name).observe(time.perf_counter() - started)
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, str(error)))
            span.end()
        LLM_CALLS.labels(model=self.model_name, outcome="error").inc()

    def on_tool_start(
        self, serialized: dict[str, Any], input_str: str, *, run_id: Any, **kwargs: Any
    ) -> None:
        key = str(run_id)
        tool_name = (serialized or {}).get("name") or "unknown_tool"
        span = self._tracer.start_span(f"tool.{tool_name}")
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", tool_name)
        span.set_attribute("tool.parameters", str(input_str)[:2000])
        span.set_attribute("input.value", str(input_str)[:2000])
        span.set_attribute("chaosbank.mode", self.mode)
        self._tool_spans[key] = (span, tool_name, time.perf_counter())

    def on_tool_end(self, output: Any, *, run_id: Any, **kwargs: Any) -> None:
        key = str(run_id)
        entry = self._tool_spans.pop(key, None)
        if not entry:
            return
        span, tool_name, _ = entry
        out_str = str(output)
        outcome = "error" if out_str.startswith("Error:") else "ok"
        if tool_name == "_Exception":
            outcome = "parsing_error"
        span.set_attribute("output.value", out_str[:4000])
        span.set_status(Status(StatusCode.ERROR, out_str[:200]) if outcome != "ok" else Status(StatusCode.OK))
        span.end()
        TOOL_CALLS.labels(tool=tool_name, outcome=outcome).inc()

    def on_tool_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        key = str(run_id)
        entry = self._tool_spans.pop(key, None)
        tool_name = "unknown_tool"
        if entry:
            span, tool_name, _ = entry
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, str(error)))
            span.end()
        TOOL_CALLS.labels(tool=tool_name, outcome="error").inc()
