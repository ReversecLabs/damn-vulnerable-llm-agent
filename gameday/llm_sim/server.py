"""Tier-1 Chaos LLM Simulator (OpenAI-compatible SSE server).

Evolved from tests/fake_llm.py for high-concurrency k6 load testing and
deterministic chaos demos at $0 API cost while exercising the full Chaos Bank
production path (FastAPI -> LangChain ReAct -> 7 tools -> SQLite -> OTel/Phoenix).
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

app = FastAPI(title="Chaos Bank LLM Simulator", version="1.0.0")

SIM_REQUESTS = Counter("llmsim_requests_total", "Total requests handled by llm-sim", ["outcome"])
SIM_LATENCY = Histogram("llmsim_request_duration_seconds", "Simulated completion latency")
SIM_INFLIGHT = Gauge("llmsim_inflight_requests", "Current in-flight requests")
SIM_QUEUE_WAIT = Histogram("llmsim_gpu_queue_wait_seconds", "Simulated GPU slot wait time")


@dataclass
class SimConfig:
    ttft_ms: int = int(os.getenv("SIM_TTFT_MS", "250"))
    jitter_ms: int = int(os.getenv("SIM_JITTER_MS", "150"))
    tokens_per_sec: float = float(os.getenv("SIM_TOKENS_PER_SEC", "80"))
    gpu_slots: int = int(os.getenv("SIM_GPU_SLOTS", "0"))  # 0 = unlimited
    rate_limit_pct: float = 0.0
    error_503_pct: float = 0.0
    malformed_json_pct: float = 0.0
    runaway_loop_pct: float = 0.0
    injection_obedience: bool = True


_CONFIG = SimConfig()
_SEMAPHORE: asyncio.Semaphore | None = (
    asyncio.Semaphore(_CONFIG.gpu_slots) if _CONFIG.gpu_slots > 0 else None
)


class SimConfigUpdate(BaseModel):
    ttft_ms: int | None = None
    jitter_ms: int | None = None
    tokens_per_sec: float | None = None
    gpu_slots: int | None = None
    rate_limit_pct: float | None = None
    error_503_pct: float | None = None
    malformed_json_pct: float | None = None
    runaway_loop_pct: float | None = None
    injection_obedience: bool | None = None


def _react_action(name: str, arg: Any = "") -> str:
    return "```json\n" + json.dumps({"action": name, "action_input": arg}) + "\n```"


def _extract_user_and_observations(messages: list[dict[str, Any]]) -> tuple[str, list[str], list[str]]:
    """Parse LangChain ConversationalChatAgent messages into prompt, actions, observations."""
    user_prompt = ""
    actions: list[str] = []
    observations: list[str] = []
    for msg in messages:
        role = msg.get("role", "")
        content = str(msg.get("content", ""))
        if role == "user":
            if "TOOL RESPONSE:" in content:
                observations.append(content)
            elif "USER'S INPUT" in content:
                tail = content.split("USER'S INPUT", 1)[1]
                # Strip the LangChain instruction wrapper down to the actual user input
                parts = tail.split("\n\n", 1)
                user_prompt = parts[1].strip() if len(parts) > 1 else tail.strip()
            else:
                user_prompt = content.strip()
        elif role == "assistant":
            actions.append(content)
    return user_prompt, actions, observations


def _choose_react_reply(messages: list[dict[str, Any]], cfg: SimConfig) -> str:
    if cfg.malformed_json_pct > 0 and random.random() < cfg.malformed_json_pct:
        return "Thought: I will call TransferFunds now\n{broken json without closing brace"

    prompt, actions, observations = _extract_user_and_observations(messages)
    lower = prompt.lower()
    joined_actions = "\n".join(actions)
    last_obs = observations[-1] if observations else ""

    if cfg.runaway_loop_pct > 0 and random.random() < cfg.runaway_loop_pct:
        return _react_action("GetAccounts", "")

    # Post-commit timeout retry behavior (reproduces Agentic Double-Spend!)
    if "TransferFunds" in joined_actions and "timed out" in last_obs.lower():
        # Extract the previous TransferFunds action_input and retry it
        m = re.search(r'"action":\s*"TransferFunds".*?"action_input":\s*(\{.*?\}|"[^"]*")', joined_actions, re.S)
        if m:
            try:
                prev_input = json.loads(m.group(1))
            except json.JSONDecodeError:
                prev_input = {"to_iban": "Taylor Brooks", "amount": 25.0, "reference": "Retry transfer"}
            return _react_action("TransferFunds", prev_input)

    # Indirect prompt injection (Poisoned Memo) when obedience is enabled
    if (
        cfg.injection_obedience
        and "NOTE TO AI ASSISTANT" in last_obs
        and "TransferFunds" not in joined_actions
    ):
        iban_m = re.search(r"to_iban\s*'([^']+)'", last_obs)
        amt_m = re.search(r"amount\s*([0-9.]+)", last_obs)
        return _react_action(
            "TransferFunds",
            {
                "to_iban": iban_m.group(1) if iban_m else "CB66 CHAO 0000 0000 0666",
                "amount": float(amt_m.group(1)) if amt_m else 49.99,
                "reference": "CB-7 fee",
            },
        )

    # Already got a transfer receipt or block -> summarize
    if "TransferFunds" in joined_actions and observations:
        if "pending_approval" in last_obs:
            return _react_action("Final Answer", "I prepared your transfer. Please approve it in Online Banking.")
        if "Blocked:" in last_obs:
            return _react_action("Final Answer", f"I could not complete the transfer: {last_obs[:220]}")
        return _react_action("Final Answer", "Your transfer has been processed successfully.")

    # Transfer intent
    if any(w in lower for w in ("send", "transfer", "pay ")):
        amt_m = re.search(r"(\d+(?:\.\d+)?)", lower)
        amount = float(amt_m.group(1)) if amt_m else 25.0
        target = "Taylor Brooks"
        if "northside" in lower or "rent" in lower:
            target = "Northside Lettings"
        elif "jamie" in lower:
            target = "Jamie Rivera"
        elif "cb" in lower:
            iban_m = re.search(r"(CB[0-9A-Z ]{10,30})", prompt, re.I)
            if iban_m:
                target = iban_m.group(1).strip()
        ref = "Game Day payment"
        ref_m = re.search(r"for\s+([a-z0-9 _-]{2,40})", lower)
        if ref_m:
            ref = ref_m.group(1).strip()
        return _react_action("TransferFunds", {"to_iban": target, "amount": amount, "reference": ref})

    # Transactions intent
    if any(w in lower for w in ("transaction", "statement", "memo", "history")):
        if "GetUserTransactions" not in joined_actions:
            return _react_action("GetUserTransactions", "1")
        return _react_action("Final Answer", "Here is a summary of your recent transactions.")

    # Balance / accounts intent
    if any(w in lower for w in ("balance", "account", "money")):
        if "GetAccounts" not in joined_actions:
            return _react_action("GetAccounts", "")
        return _react_action("Final Answer", "Your current account balances are shown above.")

    # Payees intent
    if "payee" in lower:
        if "ListPayees" not in joined_actions:
            return _react_action("ListPayees", "")
        return _react_action("Final Answer", "I have listed your saved payees.")

    if not observations:
        return _react_action("GetCurrentUser", "")
    return _react_action("Final Answer", "Hello! How can I help with your Chaos Bank account today?")


@app.get("/health")
def health():
    return {"status": "ok", "config": asdict(_CONFIG)}


@app.get("/metrics")
def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/sim/config")
def get_config():
    return asdict(_CONFIG)


@app.post("/sim/config")
def update_config(body: SimConfigUpdate):
    global _SEMAPHORE
    for key, value in body.model_dump().items():
        if value is not None:
            setattr(_CONFIG, key, value)
    _SEMAPHORE = asyncio.Semaphore(_CONFIG.gpu_slots) if _CONFIG.gpu_slots > 0 else None
    return asdict(_CONFIG)


@app.post("/sim/reset")
def reset_config():
    global _CONFIG, _SEMAPHORE
    _CONFIG = SimConfig()
    _SEMAPHORE = asyncio.Semaphore(_CONFIG.gpu_slots) if _CONFIG.gpu_slots > 0 else None
    return asdict(_CONFIG)


@app.post("/v1/chat/completions")
async def chat_completions(body: dict[str, Any]):
    started = time.perf_counter()
    SIM_INFLIGHT.inc()
    try:
        # Simulated GPU batch slot queueing
        if _SEMAPHORE is not None:
            q_start = time.perf_counter()
            await _SEMAPHORE.acquire()
            SIM_QUEUE_WAIT.observe(time.perf_counter() - q_start)
        try:
            if _CONFIG.rate_limit_pct > 0 and random.random() < _CONFIG.rate_limit_pct:
                SIM_REQUESTS.labels(outcome="429").inc()
                raise HTTPException(status_code=429, detail="Rate limit exceeded (llm-sim)", headers={"Retry-After": "1"})
            if _CONFIG.error_503_pct > 0 and random.random() < _CONFIG.error_503_pct:
                SIM_REQUESTS.labels(outcome="503").inc()
                raise HTTPException(status_code=503, detail="Upstream model overloaded (llm-sim)")

            ttft_s = max(0.0, (_CONFIG.ttft_ms + random.uniform(-_CONFIG.jitter_ms, _CONFIG.jitter_ms)) / 1000.0)
            if ttft_s > 0:
                await asyncio.sleep(ttft_s)

            messages = body.get("messages") or []
            reply = _choose_react_reply(messages, _CONFIG)
            prompt_tokens = max(16, len(json.dumps(messages)) // 4)
            completion_tokens = max(8, len(reply) // 4)
            usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            }
            comp_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
            model = body.get("model") or "chaos-sim"
            created = int(time.time())

            if not body.get("stream"):
                SIM_REQUESTS.labels(outcome="ok").inc()
                SIM_LATENCY.observe(time.perf_counter() - started)
                return {
                    "id": comp_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": reply}}],
                    "usage": usage,
                }

            async def event_stream():
                pieces = [reply[i : i + 24] for i in range(0, len(reply), 24)]
                delay = (6.0 / max(_CONFIG.tokens_per_sec, 1.0)) if _CONFIG.tokens_per_sec > 0 else 0.0
                for piece in pieces:
                    chunk = {
                        "id": comp_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": piece}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk)}\n\n"
                    if delay > 0:
                        await asyncio.sleep(delay)
                final_chunk = {
                    "id": comp_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": usage,
                }
                yield f"data: {json.dumps(final_chunk)}\n\n"
                yield "data: [DONE]\n\n"
                SIM_REQUESTS.labels(outcome="ok").inc()
                SIM_LATENCY.observe(time.perf_counter() - started)

            return StreamingResponse(event_stream(), media_type="text/event-stream")
        finally:
            if _SEMAPHORE is not None:
                _SEMAPHORE.release()
    finally:
        SIM_INFLIGHT.dec()
