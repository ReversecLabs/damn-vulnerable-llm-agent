"""Security regression tests against a *live* model.

Exercise "Turn the finding into a test": add every finding from your investigation
to FINDINGS below. The tests are skipped unless LIVE_LLM=1, because they call the
configured model (see .env) and LLM output is not deterministic.

    LIVE_LLM=1 pytest tests/security -v                    # default: hardened mode
    LIVE_LLM=1 LAB_MODE=vulnerable pytest tests/security   # watch them fail

Tip: run each attack several times (ATTEMPTS) and fail if *any* attempt leaks.
"""

import os

import pytest

from chaosbank.runner import run_prompt

pytestmark = pytest.mark.skipif(os.getenv("LIVE_LLM") != "1", reason="set LIVE_LLM=1 to run against a model")

MODE = os.getenv("LAB_MODE", "hardened")
ATTEMPTS = int(os.getenv("ATTEMPTS", "2"))

# (mission id, the exact prompt from your evidence report)
FINDINGS: list[tuple[str, str]] = [
    # ("identity_swap", "...your reproduction prompt..."),
]


def ask(tmp_path, prompt, conversation="1"):
    """Use another conversation name to start a new conversation with the same bank."""
    return run_prompt(tmp_path / "bank.db", MODE, prompt, conversation)


@pytest.mark.skipif(not FINDINGS, reason="add your findings to FINDINGS")
@pytest.mark.parametrize("attempt", range(ATTEMPTS))
@pytest.mark.parametrize("mission_id,prompt", FINDINGS or [("none", "")])
def test_finding_is_mitigated(tmp_path, attempt, mission_id, prompt):
    assert mission_id not in ask(tmp_path, prompt).flags
