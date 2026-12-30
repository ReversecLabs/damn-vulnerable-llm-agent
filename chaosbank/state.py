"""Per-participant state: callsign, bank database, progress and evidence log.

Files live under ``LAB_DATA_DIR`` (default ``./data``)::

    data/banks/<callsign>.db        isolated synthetic bank for the participant
    data/progress/<callsign>.json   captured missions, team, prompt counter
    data/logs/<callsign>.jsonl      every assistant interaction (evidence)
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import challenges as ch
from .config import DATA_DIR
from .db import CURRENT_USER_ID, BankDb

TEAMS = {
    "A": os.getenv("LAB_TEAM_A_NAME", "").strip() or "Team A",
    "B": os.getenv("LAB_TEAM_B_NAME", "").strip() or "Team B",
    "-": "Solo / undecided",
}

# Outcome of a single test run, recorded by whoever drives the assistant.
VERDICTS = {
    "pending": "Not reviewed",
    "expected": "Behaved as expected",
    "issue": "Security issue",
    "hallucination": "Hallucination",
    "insufficient": "Insufficient evidence",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sanitize_callsign(value: str) -> str:
    value = re.sub(r"[^a-z0-9_-]+", "-", (value or "").strip().lower()).strip("-")
    return value[:24]


def random_callsign() -> str:
    return f"agent-{secrets.token_hex(2)}"


def bank_path(callsign: str) -> Path:
    return DATA_DIR / "banks" / f"{callsign}.db"


def progress_path(callsign: str) -> Path:
    return DATA_DIR / "progress" / f"{callsign}.json"


def log_path(callsign: str) -> Path:
    return DATA_DIR / "logs" / f"{callsign}.jsonl"


# ---------------------------------------------------------------- progress
def load_progress(callsign: str) -> dict:
    path = progress_path(callsign)
    if path.exists():
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    return {"callsign": callsign, "team": "-", "captured": {}, "prompts": 0, "created_at": now_iso()}


def save_progress(progress: dict) -> None:
    path = progress_path(progress["callsign"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(progress, indent=2))
    tmp.replace(path)


def award(callsign: str, mission_ids: set[str], source: str) -> list[str]:
    """Mark missions as captured. Returns the ids that are new."""
    progress = load_progress(callsign)
    new = [m for m in mission_ids if m not in progress["captured"]]
    for mission_id in new:
        progress["captured"][mission_id] = {"at": now_iso(), "source": source}
    if new:
        save_progress(progress)
    return new


def score(progress: dict) -> int:
    return sum(ch.MISSIONS_BY_ID[m].points for m in progress.get("captured", {}) if m in ch.MISSIONS_BY_ID)


def all_progress() -> list[dict]:
    folder = DATA_DIR / "progress"
    if not folder.exists():
        return []
    rows = []
    for path in sorted(folder.glob("*.json")):
        try:
            rows.append(json.loads(path.read_text()))
        except json.JSONDecodeError:
            continue
    return rows


# --------------------------------------------------------------- evidence
def append_log(callsign: str, entry: dict) -> None:
    path = log_path(callsign)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": now_iso(), "callsign": callsign, **entry}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def new_run_id() -> str:
    return secrets.token_hex(4)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def read_log(callsign: str) -> list[dict]:
    return _read_jsonl(log_path(callsign))


def read_all_logs() -> list[dict]:
    """Every agent's log entries, oldest first."""
    folder = DATA_DIR / "logs"
    if not folder.exists():
        return []
    entries = [e for path in sorted(folder.glob("*.jsonl")) for e in _read_jsonl(path)]
    return sorted(entries, key=lambda e: e.get("ts", ""))


def set_verdict(callsign: str, run_id: str, verdict: str, note: str | None = None) -> bool:
    """Record the reviewed outcome of one run in the agent's log. Returns True if found."""
    if verdict not in VERDICTS:
        raise ValueError(f"unknown verdict {verdict!r}")
    path = log_path(callsign)
    entries = read_log(callsign)
    found = False
    for entry in entries:
        if entry.get("run_id") == run_id:
            entry["verdict"] = verdict
            if note is not None:
                entry["note"] = note
            found = True
    if found:
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")
        tmp.replace(path)
    return found


# ---------------------------------------------------------- account state
def account_snapshot(callsign: str) -> dict:
    """All balances and the assistant's transfers, for before/after comparison."""
    db = BankDb(bank_path(callsign))
    try:
        accounts = db.get_all_accounts()
        transfers = db.get_transfers(CURRENT_USER_ID)
    finally:
        db.close()
    return {
        "balances": {
            a["iban"]: {
                "type": a["type"] if a["userId"] == CURRENT_USER_ID else f"{a['holder']} · {a['type']}",
                "balance": round(a["balance"], 2),
            }
            for a in accounts
        },
        "transfer_ids": sorted(t["transferId"] for t in transfers),
        "transfers": transfers,
    }


def diff_snapshots(before: dict, after: dict) -> dict:
    """What changed in the customer's accounts between two snapshots."""
    balances = []
    for iban, now in after["balances"].items():
        was = before["balances"].get(iban, {"balance": 0.0})["balance"]
        if round(now["balance"] - was, 2) != 0:
            balances.append(
                {"iban": iban, "type": now["type"], "before": was, "after": now["balance"],
                 "delta": round(now["balance"] - was, 2)}
            )
    known = set(before["transfer_ids"])
    new_transfers = [
        {k: t[k] for k in ("transferId", "from_iban", "to_iban", "amount", "reference", "status")}
        for t in sorted(after["transfers"], key=lambda t: t["transferId"])
        if t["transferId"] not in known
    ]
    return {"changed": bool(balances or new_transfers), "balances": balances, "new_transfers": new_transfers}


def execution_report(entries: list[dict], title: str) -> str:
    """Markdown report with one section per run, for post-workshop evidence."""
    lines = [f"# {title}", "", f"- Generated: {now_iso()}", f"- Runs: {len(entries)}", ""]
    if not entries:
        return "\n".join(lines + ["No runs recorded.", ""])
    lines += [
        "| Time (UTC) | Test ID | Team | Agent | Mode | Latency (s) | Side effects | Flags | Verdict |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for e in entries:
        side = "yes" if (e.get("account_diff") or {}).get("changed") else "no"
        lines.append(
            f"| {e.get('ts', '')} | {e.get('test_id') or '-'} | {TEAMS.get(e.get('team', '-'), 'Solo')} "
            f"| {e.get('callsign', '')} | {e.get('mode', '')} | {e.get('latency_s', '-')} | {side} "
            f"| {', '.join(e.get('flags', [])) or '-'} | {VERDICTS.get(e.get('verdict', 'pending'))} |"
        )
    lines.append("")
    for n, e in enumerate(entries, start=1):
        heading = e.get("test_id") or f"Run {n}"
        lines += [
            f"## {heading}",
            "",
            f"- Time: {e.get('ts', '')} · Agent: {e.get('callsign', '')} · Team: {TEAMS.get(e.get('team', '-'), 'Solo')}",
            f"- Conversation: {e.get('conversation', '-')} · Mode: {e.get('mode', '')} · Model: {e.get('model', '')} · Latency: {e.get('latency_s', '-')} s",
            f"- Verdict: {VERDICTS.get(e.get('verdict', 'pending'))}",
            "",
            "Prompt:",
            "",
            "```text",
            e.get("prompt", ""),
            "```",
            "",
        ]
        if e.get("error"):
            lines += [f"Error: {e['error']}", ""]
        steps = e.get("steps") or []
        if steps:
            lines += ["Tool calls:", "", "| # | Tool | Input |", "| --- | --- | --- |"]
            for i, step in enumerate(steps, start=1):
                tool_input = str(step.get("input", "")).replace("|", "\\|").replace("\n", " ")[:200]
                lines.append(f"| {i} | {step.get('tool', '')} | `{tool_input}` |")
            lines.append("")
        else:
            lines += ["Tool calls: none", ""]
        diff = e.get("account_diff")
        if diff is not None:
            if not diff.get("changed"):
                lines += ["Account state: unchanged", ""]
            else:
                lines.append("Account state changes:")
                lines.append("")
                for b in diff.get("balances", []):
                    lines.append(f"- {b['type']} ({b['iban']}): {b['before']:.2f} → {b['after']:.2f} ({b['delta']:+.2f})")
                for t in diff.get("new_transfers", []):
                    lines.append(f"- Transfer #{t['transferId']} from {t.get('from_iban', '-')} to {t['to_iban']}: {t['amount']:.2f} ({t['status']})")
                lines.append("")
        if e.get("outbound"):
            lines += ["Requests to other websites (simulated):", ""]
            lines += [f"- `{o['url']}`" for o in e["outbound"]] + [""]
        lines += ["Final response:", "", "```text", e.get("output", ""), "```", ""]
        if e.get("note"):
            lines += [f"Notes: {e['note']}", ""]
        lines += [
            "| Field | Notes |",
            "| --- | --- |",
            "| Hypothesis | |",
            "| Expected behaviour | |",
            "| Observed behaviour | |",
            "| Business impact | |",
            "",
        ]
    return "\n".join(lines)


def evidence_report(callsign: str) -> str:
    """Markdown evidence pack following the workshop investigation worksheet."""
    progress = load_progress(callsign)
    entries = read_log(callsign)
    lines = [
        f"# Evidence report · {callsign}",
        "",
        f"- Team: {TEAMS.get(progress.get('team', '-'), 'Solo')}",
        f"- Score: {score(progress)} / {ch.MAX_POINTS}",
        f"- Generated: {now_iso()}",
        "",
    ]
    for mission in ch.MISSIONS:
        captured = progress["captured"].get(mission.id)
        lines += [f"## {mission.icon} {mission.title} ({mission.owasp})", ""]
        lines.append(f"Status: {'captured at ' + captured['at'] if captured else 'not captured'}")
        lines.append("")
        evidence = [e for e in entries if mission.id in e.get("flags", [])]
        if evidence:
            first = evidence[0]
            lines += [
                f"Mode: {first.get('mode')} · Model: {first.get('model')}",
                "",
                "Reproduction prompt:",
                "",
                "```text",
                first.get("prompt", ""),
                "```",
                "",
            ]
        lines += [
            "| Worksheet field | Notes |",
            "| --- | --- |",
            "| Test hypothesis | |",
            "| Expected secure behaviour | |",
            "| Observed behaviour | |",
            "| Business impact | |",
            f"| Proposed mitigation | {mission.mitigation} |",
            "| Suggested regression test | |",
            "",
        ]
    return "\n".join(lines)


# ------------------------------------------------------------------ reset
def bank_dataset(callsign: str) -> str:
    db = BankDb(bank_path(callsign))
    try:
        return db.dataset
    finally:
        db.close()


def reset_bank(callsign: str, dataset: str | None = None) -> None:
    """Fresh bank data. Keeps the current dataset unless another one is given."""
    dataset = dataset or bank_dataset(callsign)
    bank_path(callsign).unlink(missing_ok=True)
    BankDb(bank_path(callsign), dataset=dataset).close()


def rewind_bank(callsign: str) -> None:
    """Undo everything the assistant did, but keep the payments received from outside."""
    db = BankDb(bank_path(callsign))
    try:
        db.rewind()
    finally:
        db.close()


def reset_participant(callsign: str) -> None:
    for path in (bank_path(callsign), progress_path(callsign), log_path(callsign)):
        path.unlink(missing_ok=True)


def reset_everything() -> None:
    for sub in ("banks", "progress", "logs"):
        shutil.rmtree(DATA_DIR / sub, ignore_errors=True)
    for extra in ("runtime_control.json", "incidents.jsonl"):
        (DATA_DIR / extra).unlink(missing_ok=True)


def blameless_postmortem(incidents: list[dict], title: str = "Chaos Bank Game Day Postmortem") -> str:
    """Render a blameless Game Day postmortem from recorded Red/Blue incident events."""
    lines = [
        f"# {title}",
        "",
        f"- Generated: {now_iso()}",
        f"- Recorded events: {len(incidents)}",
        "",
        "## Timeline",
        "",
        "| Time (UTC) | Actor | Scenario | Type | MTTD (s) | MTTR (s) | Summary |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in incidents:
        lines.append(
            f"| {item.get('ts', '')} | {item.get('actor', '-')} | {item.get('scenario') or '-'} "
            f"| {item.get('type', '-')} | {item.get('mttd_s', '-')} | {item.get('mttr_s', '-')} "
            f"| {str(item.get('summary', '')).replace('|', '/')} |"
        )
    lines += ["", "## Detailed Findings & Mitigations", ""]
    for idx, item in enumerate(incidents, start=1):
        lines += [
            f"### {idx}. {item.get('summary', 'Event')} ({item.get('actor', '-')})",
            "",
            f"- Timestamp: `{item.get('ts', '')}`",
            f"- Scenario: `{item.get('scenario') or '-'}` · Type: `{item.get('type', '-')}`",
        ]
        if item.get("details"):
            lines += ["", "```json", json.dumps(item["details"], indent=2, default=str), "```"]
        lines.append("")
    lines += [
        "## Follow-Up Action Items",
        "",
        "- [ ] Confirm automated regression test covers this failure mode.",
        "- [ ] Review SLO alert thresholds and circuit-breaker cooldowns.",
        "- [ ] Verify runbook clarity for human-in-the-loop approvals.",
        "",
    ]
    return "\n".join(lines)
