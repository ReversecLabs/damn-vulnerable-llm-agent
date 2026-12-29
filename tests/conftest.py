import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("LAB_FLAG_SECRET", "test-secret")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    from chaosbank import state

    monkeypatch.setattr(state, "DATA_DIR", tmp_path)
    return tmp_path


@pytest.fixture()
def fake_llm(monkeypatch):
    """Points the app's normal LLM configuration at a local fake model server."""
    from fake_llm import FakeLLMServer

    server = FakeLLMServer()
    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_MODEL", "fake")
    monkeypatch.setenv("LLM_BASE_URL", server.base_url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield server
    server.close()
