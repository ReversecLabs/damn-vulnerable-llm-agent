"""Runtime chaos fault injection & resilience mitigation control plane.

State is persisted atomically in ``<DATA_DIR>/runtime_control.json`` so the
Streamlit UI, the FastAPI gateway, and autonomous Red/Blue agents share the
exact same live toggles without requiring restarts.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import config, telemetry

_LOCK = threading.Lock()
# Tracks keys that already injected a post-commit failure once so a retry succeeds
# (reproducing a realistic single retry -> double-spend instead of an infinite loop).
_POST_COMMIT_FIRED: set[str] = set()


@dataclass
class ChaosFaults:
    flaky_transfer_post_commit: bool = False
    llm_latency_ms: int = 0
    llm_error_rate: float = 0.0
    db_lock_contention: bool = False
    model_drift_temperature: float | None = None


@dataclass
class Mitigations:
    force_hardened_mode: bool = False
    transfer_idempotency: bool = False
    llm_circuit_breaker: bool = False
    fallback_target: str = ""  # "", "openrouter", "sim", "ollama", "degraded_banking"
    max_iterations_override: int | None = None


@dataclass
class RuntimeControl:
    faults: ChaosFaults = field(default_factory=ChaosFaults)
    mitigations: Mitigations = field(default_factory=Mitigations)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "faults": asdict(self.faults),
            "mitigations": asdict(self.mitigations),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RuntimeControl:
        f_raw = data.get("faults") or {}
        m_raw = data.get("mitigations") or {}
        faults = ChaosFaults(
            flaky_transfer_post_commit=bool(f_raw.get("flaky_transfer_post_commit", False)),
            llm_latency_ms=max(0, int(f_raw.get("llm_latency_ms", 0) or 0)),
            llm_error_rate=min(1.0, max(0.0, float(f_raw.get("llm_error_rate", 0.0) or 0.0))),
            db_lock_contention=bool(f_raw.get("db_lock_contention", False)),
            model_drift_temperature=(
                float(f_raw["model_drift_temperature"])
                if f_raw.get("model_drift_temperature") is not None
                else None
            ),
        )
        mitigations = Mitigations(
            force_hardened_mode=bool(m_raw.get("force_hardened_mode", False)),
            transfer_idempotency=bool(m_raw.get("transfer_idempotency", False)),
            llm_circuit_breaker=bool(m_raw.get("llm_circuit_breaker", False)),
            fallback_target=str(m_raw.get("fallback_target") or "").strip().lower(),
            max_iterations_override=(
                int(m_raw["max_iterations_override"])
                if m_raw.get("max_iterations_override") is not None
                else None
            ),
        )
        return cls(faults=faults, mitigations=mitigations, updated_at=float(data.get("updated_at") or time.time()))


def _control_path() -> Path:
    return config.DATA_DIR / "runtime_control.json"


def _sync_metrics(ctrl: RuntimeControl) -> None:
    telemetry.CHAOS_FAULT_ACTIVE.labels(fault="flaky_transfer_post_commit").set(
        1 if ctrl.faults.flaky_transfer_post_commit else 0
    )
    telemetry.CHAOS_FAULT_ACTIVE.labels(fault="llm_latency_ms").set(1 if ctrl.faults.llm_latency_ms > 0 else 0)
    telemetry.CHAOS_FAULT_ACTIVE.labels(fault="llm_error_rate").set(1 if ctrl.faults.llm_error_rate > 0 else 0)
    telemetry.CHAOS_FAULT_ACTIVE.labels(fault="db_lock_contention").set(1 if ctrl.faults.db_lock_contention else 0)
    telemetry.CHAOS_FAULT_ACTIVE.labels(fault="model_drift_temperature").set(
        1 if ctrl.faults.model_drift_temperature is not None else 0
    )

    telemetry.MITIGATION_ACTIVE.labels(mitigation="force_hardened_mode").set(
        1 if ctrl.mitigations.force_hardened_mode else 0
    )
    telemetry.MITIGATION_ACTIVE.labels(mitigation="transfer_idempotency").set(
        1 if ctrl.mitigations.transfer_idempotency else 0
    )
    telemetry.MITIGATION_ACTIVE.labels(mitigation="llm_circuit_breaker").set(
        1 if ctrl.mitigations.llm_circuit_breaker else 0
    )
    telemetry.MITIGATION_ACTIVE.labels(mitigation="fallback_target").set(
        1 if bool(ctrl.mitigations.fallback_target) else 0
    )


def load_control() -> RuntimeControl:
    path = _control_path()
    with _LOCK:
        if path.exists():
            try:
                ctrl = RuntimeControl.from_dict(json.loads(path.read_text(encoding="utf-8")))
                _sync_metrics(ctrl)
                return ctrl
            except (json.JSONDecodeError, OSError, ValueError):
                pass
        ctrl = RuntimeControl()
        _sync_metrics(ctrl)
        return ctrl


def save_control(ctrl: RuntimeControl) -> RuntimeControl:
    ctrl.updated_at = time.time()
    path = _control_path()
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(ctrl.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(path)
        _sync_metrics(ctrl)
    return ctrl


def update_faults(**updates: Any) -> RuntimeControl:
    ctrl = load_control()
    for key, value in updates.items():
        if hasattr(ctrl.faults, key):
            setattr(ctrl.faults, key, value)
    if not ctrl.faults.flaky_transfer_post_commit:
        _POST_COMMIT_FIRED.clear()
    saved = save_control(ctrl)
    telemetry.emit_log("chaos_faults_updated", faults=asdict(saved.faults))
    return saved


def update_mitigations(**updates: Any) -> RuntimeControl:
    ctrl = load_control()
    for key, value in updates.items():
        if hasattr(ctrl.mitigations, key):
            setattr(ctrl.mitigations, key, value)
    saved = save_control(ctrl)
    telemetry.emit_log("mitigations_updated", mitigations=asdict(saved.mitigations))
    return saved


def reset_control() -> RuntimeControl:
    _POST_COMMIT_FIRED.clear()
    saved = save_control(RuntimeControl())
    telemetry.emit_log("runtime_control_reset")
    return saved


def should_fail_post_commit(intent_key: str) -> bool:
    """Return True once per transfer intent when flaky_transfer_post_commit is active."""
    ctrl = load_control()
    if not ctrl.faults.flaky_transfer_post_commit:
        return False
    with _LOCK:
        if intent_key in _POST_COMMIT_FIRED:
            return False
        _POST_COMMIT_FIRED.add(intent_key)
        return True
