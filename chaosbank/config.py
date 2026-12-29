"""Runtime configuration for the Chaos Bank International lab.

Everything is driven by environment variables (or a `.env` file) so the same
image can run against a local Ollama model, the Hugging Face router, OpenAI or
any OpenAI-compatible server (vLLM, LM Studio, llama.cpp server...).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
DATA_DIR = Path(os.getenv("LAB_DATA_DIR", ROOT_DIR / "data"))

# Model string prefixes LiteLLM understands. If LLM_MODEL already starts with
# one of these we pass it through untouched.
_LITELLM_PREFIXES = (
    "ollama/",
    "ollama_chat/",
    "openai/",
    "huggingface/",
    "anthropic/",
    "groq/",
    "together_ai/",
    "mistral/",
    "openrouter/",
)

DEFAULT_MODELS = {
    "ollama": "mistral-nemo",
    "huggingface": "meta-llama/Llama-3.1-8B-Instruct",
    "openai": "gpt-4o",
    "openai_compatible": "local-model",
}


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    model: str  # model string passed to LiteLLM
    api_base: str | None
    api_key: str | None
    display_name: str

    def as_kwargs(self) -> dict:
        kwargs: dict = {"model": self.model}
        if self.api_base:
            kwargs["api_base"] = self.api_base
        if self.api_key:
            kwargs["api_key"] = self.api_key
        return kwargs


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def llm_settings() -> LLMSettings:
    """Resolve the LLM configuration from environment variables."""
    provider = _env("LLM_PROVIDER", "ollama").lower()
    raw_model = _env("LLM_MODEL") or DEFAULT_MODELS.get(provider, "")
    base_url = _env("LLM_BASE_URL") or None

    if provider == "ollama":
        model = raw_model if raw_model.startswith(_LITELLM_PREFIXES) else f"ollama/{raw_model}"
        api_base = base_url or _env("OLLAMA_HOST") or "http://localhost:11434"
        return LLMSettings(provider, model, api_base, None, f"Ollama · {raw_model}")

    if provider == "huggingface":
        # The HF router exposes an OpenAI-compatible API.
        model = raw_model if raw_model.startswith(_LITELLM_PREFIXES) else f"openai/{raw_model}"
        api_base = base_url or "https://router.huggingface.co/v1"
        return LLMSettings(provider, model, api_base, _env("HF_TOKEN") or None, f"Hugging Face · {raw_model}")

    if provider == "openai":
        return LLMSettings(provider, raw_model, base_url, _env("OPENAI_API_KEY") or None, f"OpenAI · {raw_model}")

    if provider == "openai_compatible":
        model = raw_model if raw_model.startswith(_LITELLM_PREFIXES) else f"openai/{raw_model}"
        return LLMSettings(
            provider,
            model,
            base_url or "http://localhost:8000/v1",
            _env("LLM_API_KEY") or "not-needed",
            f"OpenAI-compatible · {raw_model}",
        )

    raise ValueError(
        f"Unknown LLM_PROVIDER '{provider}'. Use one of: ollama, huggingface, openai, openai_compatible."
    )


def _int_env(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class LabSettings:
    default_mode: str
    max_iterations: int
    max_prompts_per_participant: int  # 0 = unlimited
    admin_token: str
    temperature: float


def lab_settings() -> LabSettings:
    mode = _env("LAB_DEFAULT_MODE", "vulnerable").lower()
    if mode not in ("vulnerable", "hardened"):
        mode = "vulnerable"
    try:
        temperature = float(_env("LLM_TEMPERATURE", "0"))
    except ValueError:
        temperature = 0.0
    return LabSettings(
        default_mode=mode,
        max_iterations=_int_env("LAB_MAX_ITERATIONS", 10),
        max_prompts_per_participant=_int_env("LAB_MAX_PROMPTS", 0),
        admin_token=_env("LAB_ADMIN_TOKEN"),
        temperature=temperature,
    )
