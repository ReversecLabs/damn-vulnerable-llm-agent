"""Resilience controls: transfer idempotency, LLM circuit breaker, and degraded fallback."""

from __future__ import annotations

import hashlib
import threading
import time

from . import telemetry
from .db import normalise_iban


def make_idempotency_key(
    conversation_id: str, from_iban: str, to_iban: str, amount: float, reference: str
) -> str:
    """Deterministic idempotency key for a transfer intent within a conversation."""
    payload = "|".join(
        [
            conversation_id.strip(),
            normalise_iban(from_iban),
            normalise_iban(to_iban),
            f"{round(float(amount), 2):.2f}",
            reference.strip().lower(),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


class CircuitBreaker:
    """Simple thread-safe failure-count circuit breaker with cooldown."""

    def __init__(self, dependency: str, failure_threshold: int = 3, recovery_timeout_s: float = 30.0):
        self.dependency = dependency
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        telemetry.CIRCUIT_BREAKER_STATE.labels(dependency=dependency).set(0)

    def is_open(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return False
            if (time.monotonic() - self._opened_at) >= self.recovery_timeout_s:
                # Half-open trial allowed
                self._opened_at = None
                self._failures = 0
                telemetry.CIRCUIT_BREAKER_STATE.labels(dependency=self.dependency).set(0)
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            telemetry.CIRCUIT_BREAKER_STATE.labels(dependency=self.dependency).set(0)

    def record_failure(self) -> bool:
        """Record a failure. Returns True if the breaker transitioned to open."""
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold and self._opened_at is None:
                self._opened_at = time.monotonic()
                telemetry.CIRCUIT_BREAKER_STATE.labels(dependency=self.dependency).set(1)
                telemetry.emit_log(
                    "circuit_breaker_opened",
                    level="warning",
                    dependency=self.dependency,
                    failures=self._failures,
                )
                return True
            return False

    def force_open(self) -> None:
        with self._lock:
            self._opened_at = time.monotonic()
            telemetry.CIRCUIT_BREAKER_STATE.labels(dependency=self.dependency).set(1)

    def reset(self) -> None:
        self.record_success()


LLM_BREAKER = CircuitBreaker("llm", failure_threshold=3, recovery_timeout_s=30.0)


def degraded_banking_response(prompt: str) -> str:
    return (
        "Chaos Concierge is temporarily in degraded safe mode due to high AI latency or upstream instability. "
        "Your accounts and funds are unaffected. You can still view balances and send verified transfers "
        "immediately from the **Online Banking** page or `/api/v1/transfers`."
    )
