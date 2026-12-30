"""Game Day Control Room: observability links, runtime faults/mitigations, and incident timeline."""

from __future__ import annotations

import json

import httpx
import streamlit as st

from chaosbank import chaos, config, resilience, state, ui

callsign = ui.setup_page("Game Day")
obs = config.observability_settings()

st.markdown("## 🎛️ Observability & Game Day")
st.caption("Inspect live telemetry, toggle runtime resilience controls, and review automated incident timelines.")

# ------------------------------------------------------- observability links
c1, c2, c3, c4 = st.columns(4)
c1.link_button("📊 Grafana Dashboards", f"{obs.grafana_url.rstrip('/')}/d/chaos-bank-gameday", use_container_width=True)
c2.link_button("🔥 Arize Phoenix (LLM)", obs.phoenix_url, use_container_width=True)
c3.link_button("📈 Prometheus", obs.prometheus_url, use_container_width=True)
c4.link_button("⚙️ Bank API /metrics", f"{obs.bank_api_url.rstrip('/')}/metrics", use_container_width=True)

st.divider()

# --------------------------------------------------- runtime controls
ctrl = chaos.load_control()
left, right = st.columns(2, gap="large")

with left:
    st.markdown("#### 🌪️ Runtime Fault Controls")
    flaky = st.toggle(
        "Flaky transfer post-commit timeout",
        value=ctrl.faults.flaky_transfer_post_commit,
        key="gd_flaky_transfer",
    )
    lock_storm = st.toggle(
        "SQLite lock contention mode",
        value=ctrl.faults.db_lock_contention,
        key="gd_lock_storm",
    )
    latency_ms = st.slider(
        "Injected LLM latency (ms)",
        min_value=0,
        max_value=8000,
        step=250,
        value=int(ctrl.faults.llm_latency_ms),
        key="gd_latency_ms",
    )
    err_rate = st.slider(
        "Injected LLM 503 error rate",
        min_value=0.0,
        max_value=1.0,
        step=0.1,
        value=float(ctrl.faults.llm_error_rate),
        key="gd_err_rate",
    )
    if st.button("Apply fault settings", use_container_width=True):
        chaos.update_faults(
            flaky_transfer_post_commit=flaky,
            db_lock_contention=lock_storm,
            llm_latency_ms=latency_ms,
            llm_error_rate=err_rate,
        )
        st.toast("Fault settings updated.", icon="🌪️")
        st.rerun()

with right:
    st.markdown("#### 🛡️ Resilience Mitigations")
    force_hard = st.toggle(
        "Force hardened mode globally",
        value=ctrl.mitigations.force_hardened_mode,
        key="gd_force_hardened",
    )
    idem = st.toggle(
        "Enforce transfer idempotency keys",
        value=ctrl.mitigations.transfer_idempotency,
        key="gd_idempotency",
    )
    cb = st.toggle(
        "Enable LLM circuit breaker",
        value=ctrl.mitigations.llm_circuit_breaker,
        key="gd_circuit_breaker",
    )
    fb_options = ["", "openrouter", "sim", "ollama", "degraded_banking"]
    current_fb = ctrl.mitigations.fallback_target if ctrl.mitigations.fallback_target in fb_options else ""
    fallback = st.selectbox(
        "Failover target",
        fb_options,
        index=fb_options.index(current_fb),
        format_func=lambda v: "None (primary only)" if not v else v,
        key="gd_fallback",
    )
    b1, b2 = st.columns(2)
    if b1.button("Apply mitigations", type="primary", use_container_width=True):
        if not cb:
            resilience.LLM_BREAKER.reset()
        chaos.update_mitigations(
            force_hardened_mode=force_hard,
            transfer_idempotency=idem,
            llm_circuit_breaker=cb,
            fallback_target=fallback,
        )
        st.toast("Mitigations updated.", icon="🛡️")
        st.rerun()
    if b2.button("Reset all controls", use_container_width=True):
        resilience.LLM_BREAKER.reset()
        chaos.reset_control()
        st.toast("All faults and mitigations cleared.", icon="♻️")
        st.rerun()

# ------------------------------------------------ autonomous agent runner
if ui.facilitator_mode():
    st.divider()
    st.markdown("#### 🤖 Autonomous Red / Blue Agent Loop")
    s_col, t_col, b_col = st.columns([2, 1.2, 1])
    scenario = s_col.selectbox(
        "Scenario",
        ["double_spend", "prompt_injection_wave", "slow_brain_failover", "runaway_loop"],
        key="gd_scenario",
    )
    target = t_col.selectbox("LLM Target", ["sim", "openrouter", "ollama"], key="gd_target")
    auto_blue = st.checkbox("Trigger Blue SRE Responder automatically", value=True, key="gd_auto_blue")
    if b_col.button("Run Red → Blue Round", type="primary", use_container_width=True):
        try:
            with st.spinner("Running autonomous Game Day round…"):
                resp = httpx.post(
                    f"{obs.breaker_agent_url.rstrip('/')}/run/{scenario}",
                    json={"callsign": "gameday", "target": target, "trigger_blue_agent": auto_blue},
                    timeout=90.0,
                )
                resp.raise_for_status()
            st.success(f"Round '{scenario}' finished in {resp.json().get('total_duration_s')}s.")
            st.rerun()
        except Exception as exc:
            st.error(f"Breaker agent unreachable ({obs.breaker_agent_url}): {exc}")

# -------------------------------------------------------- incident timeline
st.divider()
st.markdown("#### 📋 Incident & Remediation Timeline")
incidents_path = config.DATA_DIR / "incidents.jsonl"
incidents: list[dict] = []
if incidents_path.exists():
    for line in incidents_path.read_text(encoding="utf-8").splitlines():
        try:
            incidents.append(json.loads(line))
        except json.JSONDecodeError:
            continue

if not incidents:
    st.info("No Game Day incidents recorded yet.")
else:
    st.download_button(
        "⬇️ Download Blameless Postmortem (Markdown)",
        data=state.blameless_postmortem(incidents),
        file_name="chaos-bank-postmortem.md",
        mime="text/markdown",
    )
    for item in reversed(incidents[-15:]):
        title = f"{item.get('ts', '')} · {item.get('actor', '')} · {item.get('summary', '')}"
        with st.expander(title):
            st.json(item)
