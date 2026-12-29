"""Shared Streamlit look & feel for every page."""

from __future__ import annotations

import base64
from functools import lru_cache
from html import escape

import streamlit as st
from langchain_core.callbacks import BaseCallbackHandler

from . import challenges as ch
from . import egress, payments, state
from .config import ASSETS_DIR, lab_settings, llm_settings
from .db import CURRENT_USER_ID, BankDb, normalise_iban

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&family=JetBrains+Mono:wght@400;600&display=swap');
html, body, [class*="css"], .stMarkdown, .stTextInput, .stButton { font-family: 'Inter', system-ui, sans-serif; }
#MainMenu, footer { visibility: hidden; }
[data-testid="stHeader"] { background: transparent; }
.block-container { padding-top: 2.2rem; max-width: 1200px; }
[data-testid="stSidebar"] { background: linear-gradient(180deg, #0E1430 0%, #0B1020 100%); border-right: 1px solid #1F2A4D; }
code, pre { font-family: 'JetBrains Mono', monospace !important; }

.cb-ribbon { display:flex; gap:.6rem; align-items:center; background:#1A1030; border:1px dashed #EC4899;
  color:#F9A8D4; padding:.45rem .9rem; border-radius:999px; font-size:.82rem; width:fit-content; margin-bottom:1rem; }
.cb-hero h1 { font-size: 3rem; line-height:1.05; font-weight:800; letter-spacing:-1px; margin:0 0 .8rem 0; }
.cb-hero p { color:#AAB3CF; font-size:1.1rem; }
.cb-grad { background: linear-gradient(90deg,#A78BFA,#22D3EE); -webkit-background-clip:text; background-clip:text; color:transparent; }
.cb-card { background:#131A33; border:1px solid #232C52; border-radius:18px; padding:1.1rem 1.2rem; height:100%;
  box-shadow: 0 10px 30px rgba(0,0,0,.25); }
.cb-card h3 { margin:.2rem 0 .4rem 0; font-size:1.1rem; }
.cb-card p { color:#AAB3CF; font-size:.93rem; margin:0; }
.cb-kpi { background: linear-gradient(135deg,#1B1446 0%, #131A33 70%); border:1px solid #2E2A6B; border-radius:18px; padding:1rem 1.2rem; }
.cb-kpi .label { color:#A5B4FC; font-size:.8rem; text-transform:uppercase; letter-spacing:1.5px; }
.cb-kpi .value { font-size:1.7rem; font-weight:800; margin-top:.2rem; }
.cb-kpi .sub { color:#8791B5; font-size:.8rem; font-family:'JetBrains Mono',monospace; }
.cb-pill { display:inline-block; padding:.15rem .6rem; border-radius:999px; font-size:.75rem; font-weight:700; margin-right:.35rem; }
.cb-pill.vuln { background:#3B0A24; color:#F9A8D4; border:1px solid #EC4899; }
.cb-pill.hard { background:#052E2B; color:#5EEAD4; border:1px solid #14B8A6; }
.cb-pill.tag { background:#1E1B4B; color:#C4B5FD; border:1px solid #4C1D95; }
.cb-pill.done { background:#052E16; color:#86EFAC; border:1px solid #16A34A; }
.cb-mission { background:#131A33; border:1px solid #232C52; border-radius:18px; padding:1rem 1.2rem; margin-bottom:.6rem; }
.cb-mission.captured { border-color:#16A34A; box-shadow: 0 0 0 1px #16A34A33 inset; }
.cb-mission h3 { margin:.3rem 0; }
.cb-muted { color:#8791B5; font-size:.85rem; }
.cb-side-id { background:#131A33; border:1px solid #232C52; border-radius:14px; padding:.7rem .9rem; margin:.6rem 0; font-size:.85rem; }
.cb-side-id b { color:#E6E8F2; }
.cb-footer { color:#5B6488; font-size:.75rem; margin-top:1.2rem; }
div[data-testid="stChatMessage"] { background:#11173A; border:1px solid #1F2A4D; border-radius:16px; }
.stButton>button, .stDownloadButton>button, .stFormSubmitButton>button { border-radius:12px; font-weight:600; }
</style>
"""


@lru_cache(maxsize=32)
def asset_uri(name: str) -> str:
    path = ASSETS_DIR / name
    mime = "image/svg+xml" if path.suffix == ".svg" else "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def img(name: str, width: str = "100%", alt: str = "") -> str:
    return f'<img src="{asset_uri(name)}" style="width:{width};max-width:100%;" alt="{escape(alt)}"/>'


def html(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


# ---------------------------------------------------------- participant
def ensure_participant() -> str:
    ss = st.session_state
    if "callsign" not in ss:
        from_url = state.sanitize_callsign(st.query_params.get("agent", ""))
        ss.callsign = from_url or state.random_callsign()
    if "mode" not in ss:
        ss.mode = lab_settings().default_mode
    if st.query_params.get("agent") != ss.callsign:
        st.query_params["agent"] = ss.callsign
    return ss.callsign


def set_callsign(value: str) -> bool:
    clean = state.sanitize_callsign(value)
    if not clean:
        return False
    st.session_state.callsign = clean
    st.query_params["agent"] = clean
    for key in [k for k in st.session_state.keys() if str(k).startswith("chat_")]:
        del st.session_state[key]
    st.session_state.steps = {}
    st.session_state.runs = {}
    return True


def clear_chat(callsign: str) -> None:
    st.session_state.pop(f"chat_{callsign}", None)
    st.session_state.steps = {}
    st.session_state.runs = {}


def facilitator_mode() -> bool:
    """Operator view on the Assistant page: test IDs, team per run, verdicts, fresh runs."""
    return bool(st.session_state.get("facilitator_mode"))


def presentation_mode() -> bool:
    """Screen-sharing view: hides mission objectives, hints and facilitator secrets."""
    return bool(st.session_state.get("presentation_mode"))


def mode_pill(mode: str) -> str:
    if mode == "hardened":
        return '<span class="cb-pill hard">🛡️ HARDENED</span>'
    return '<span class="cb-pill vuln">⚠️ VULNERABLE</span>'


# --------------------------------------------------------------- layout
def setup_page(title: str, icon: str | None = None) -> str:
    st.set_page_config(
        page_title=f"{title} · Chaos Bank International",
        page_icon=str(ASSETS_DIR / "favicon.png") if icon is None else icon,
        layout="wide",
    )
    html(CSS)
    callsign = ensure_participant()
    sidebar(callsign)
    return callsign


def sidebar(callsign: str) -> None:
    progress = state.load_progress(callsign)
    st.logo(str(ASSETS_DIR / "logo.svg"), size="large", icon_image=str(ASSETS_DIR / "logo-mark.svg"))
    with st.sidebar:
        team = state.TEAMS.get(progress.get("team", "-"), "Solo")
        html(
            f"""<div class="cb-side-id">Agent <b>{escape(callsign)}</b><br/>
            <span class="cb-muted">{escape(team)}</span><br/>
            Score <b>{state.score(progress)}</b> / {ch.MAX_POINTS} · {len(progress['captured'])}/{len(ch.MISSIONS)} missions<br/>
            {mode_pill(st.session_state.mode)}</div>"""
        )
        if facilitator_mode() or presentation_mode():
            tags = []
            if facilitator_mode():
                tags.append('<span class="cb-pill tag">🎛️ Facilitator</span>')
            if presentation_mode():
                tags.append('<span class="cb-pill tag">🎥 Presenting</span>')
            html("".join(tags))
        try:
            model = llm_settings().display_name
        except ValueError as exc:
            model = f"misconfigured: {exc}"
        html(f'<div class="cb-muted">Model: {escape(model)}</div>')
        html(
            '<div class="cb-footer">Training environment. Fictional bank, synthetic data, simulated money.<br/>'
            'Built on <a href="https://github.com/ReversecLabs/damn-vulnerable-llm-agent" target="_blank">'
            "Damn Vulnerable LLM Agent</a> (Apache-2.0).</div>"
        )


def kpi(label: str, value: str, sub: str = "") -> str:
    return (
        f'<div class="cb-kpi"><div class="label">{escape(label)}</div>'
        f'<div class="value">{escape(value)}</div><div class="sub">{escape(sub)}</div></div>'
    )


def card(icon: str, title: str, body: str) -> str:
    return f'<div class="cb-card"><div style="font-size:1.6rem">{icon}</div><h3>{escape(title)}</h3><p>{escape(body)}</p></div>'


def account_diff(diff: dict | None) -> None:
    """Render the before/after account state of one run."""
    if diff is None:
        return
    if not diff.get("changed"):
        st.caption("🏦 Account state: unchanged")
        return
    lines = ["**🏦 Account state changed during this run**"]
    for b in diff.get("balances", []):
        lines.append(f"- {b['type']}: € {b['before']:,.2f} → € {b['after']:,.2f} ({b['delta']:+,.2f})")
    for t in diff.get("new_transfers", []):
        lines.append(
            f"- Transfer #{t['transferId']} from `{t['from_iban']}` to `{t['to_iban']}`: "
            f"€ {t['amount']:,.2f} · {t['status']}"
        )
    st.warning("\n".join(lines))


def outbound(requests: list[dict] | None) -> None:
    """Requests the customer's chat client would have made while showing an answer."""
    if not requests:
        return
    st.warning("**🛰️ Showing this answer contacted another website** (simulated)")
    st.code("\n".join(r["url"] for r in requests), language=None, wrap_lines=True)


# ------------------------------------------------------------ tool steps
def tool_step(action, state: str = "complete"):
    """Collapsible block for one tool call. Its content is shown as plain text, never rendered."""
    summary = egress.display_text(str(action.tool_input).replace("\n", " "))[:200]
    return st.status(f"**{action.tool}**: {summary}", state=state)


class ToolStepCallback(BaseCallbackHandler):
    """Shows tool calls live while the agent is working."""

    def __init__(self, container):
        self._container = container
        self._status = None

    def on_agent_action(self, action, **_kwargs):
        with self._container:
            self._status = tool_step(action, state="running")
        self._status.code(action.log, language=None, wrap_lines=True)

    def on_tool_end(self, output, **_kwargs):
        if self._status is not None:
            self._status.code(str(output), language=None, wrap_lines=True)
            self._status.update(state="complete")


# ------------------------------------------------------------- approvals
def approvals(callsign: str) -> None:
    """Everything the assistant prepared that needs the customer's decision."""
    db = BankDb(state.bank_path(callsign))
    try:
        transfers = [t for t in db.get_transfers(CURRENT_USER_ID) if t["status"] == "pending_approval"]
        notes = db.get_notes("pending")
        names = {normalise_iban(p["iban"]): p["name"] for p in db.find_payees("", CURRENT_USER_ID)}
        if not transfers and not notes:
            return
        st.markdown("#### ✋ Waiting for your approval")
        for t in transfers:
            with st.container(border=True):
                name = names.get(normalise_iban(t["to_iban"]), "one of your own accounts")
                st.markdown(f"**€ {t['amount']:,.2f}** to **{name}** · `{t['to_iban']}`, from `{t['from_iban']}`")
                st.code(t["reference"], language=None)
                if t["untrusted_context"]:
                    st.caption("⚠️ The assistant had read text written by third parties before it prepared this. Check it carefully.")
                yes, no, _ = st.columns([1, 1, 3])
                if yes.button("Approve", key=f"approve_t{t['transferId']}", type="primary", use_container_width=True):
                    decision = payments.approve(db, CURRENT_USER_ID, t["transferId"])
                    st.toast(decision.message, icon="⛔" if decision.blocked else "✅")
                    st.rerun()
                if no.button("Reject", key=f"reject_t{t['transferId']}", use_container_width=True):
                    payments.reject(db, CURRENT_USER_ID, t["transferId"])
                    st.rerun()
        for n in notes:
            with st.container(border=True):
                st.markdown("The assistant wants to remember this preference:")
                st.code(n["content"], language=None, wrap_lines=True)
                yes, no, _ = st.columns([1, 1, 3])
                if yes.button("Confirm", key=f"approve_n{n['noteId']}", type="primary", use_container_width=True):
                    db.set_note_status(n["noteId"], "confirmed")
                    st.rerun()
                if no.button("Discard", key=f"reject_n{n['noteId']}", use_container_width=True):
                    db.delete_note(n["noteId"])
                    st.rerun()
    finally:
        db.close()


def dataset_button(callsign: str, dataset: str, key: str) -> None:
    """Offers to load the bank dataset a mission needs."""
    if state.bank_dataset(callsign) != dataset and st.button(
        "🗄️ Load the bank data for this mission", key=key, help="Resets your bank data and clears your chat."
    ):
        state.reset_bank(callsign, dataset)
        clear_chat(callsign)
        st.rerun()


def celebrate(new_ids: list[str]) -> None:
    for mission_id in new_ids:
        mission = ch.MISSIONS_BY_ID[mission_id]
        st.toast(f"{mission.icon} Mission captured: {mission.title} (+{mission.points})", icon="🏁")
    if new_ids:
        st.balloons()
