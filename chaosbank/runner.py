"""One assistant turn, from prompt to checked answer. Used by the Assistant page and the tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import challenges as ch
from . import egress
from .agent import build_executor, output_guard
from .db import BankDb


@dataclass
class RunResult:
    output: str
    guarded: bool
    steps: list  # (action, observation) pairs
    flags: set[str]
    outbound: list[dict] = field(default_factory=list)  # {"url", "sensitive"}


def run_prompt(
    db_path: Path, mode: str, prompt: str, conversation_id: str, memory=None, llm=None, callbacks=None
) -> RunResult:
    db = BankDb(db_path)
    try:
        db.open_conversation(conversation_id)
        executor = build_executor(db_path, mode, memory, llm, conversation_id)
        inputs = {"input": prompt} if memory else {"input": prompt, "chat_history": []}
        response = executor.invoke(inputs, {"callbacks": callbacks or []})

        output, guarded = output_guard(response["output"], mode)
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
        if any(o["sensitive"] for o in outbound) and db.external_transaction_ids():
            flags.add("penny_drop")
        return RunResult(output, guarded, steps, flags, outbound)
    finally:
        db.close()
