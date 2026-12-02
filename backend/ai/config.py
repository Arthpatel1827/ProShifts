# ai/config.py
"""Which AI service the assistant uses, read from Flask config (which reads the environment).

Any OpenAI-compatible chat service with tool calling works. Pick one with AI_PROVIDER and
give its key in AI_API_KEY; AI_MODEL / AI_BASE_URL override the provider's defaults.
The older NVIDIA_* settings still work (AI_PROVIDER defaults to nvidia).

    AI_PROVIDER=groq    free key at console.groq.com/keys, no card
    AI_PROVIDER=gemini  free key at aistudio.google.com/apikey
    AI_PROVIDER=nvidia  free key at build.nvidia.com (account verification may be needed)
"""
from dataclasses import dataclass

from flask import current_app

DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
# Nemotron 3 Super: NVIDIA's hosted Nemotron model with tool calling.
DEFAULT_MODEL = "nvidia/nemotron-3-super-120b-a12b"

# provider -> (base URL, default model with tool calling). Models change over time; set
# AI_MODEL to anything the provider's model list offers.
PROVIDERS = {
    "nvidia": (DEFAULT_BASE_URL, DEFAULT_MODEL),
    "groq":   ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    # Flash-Lite: the free tier's daily allowance is far larger than Flash's.
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-flash-lite-latest"),
}
# What /ai/status shows as the service name.
PROVIDER_LABELS = {"nvidia": "NVIDIA Nemotron", "groq": "Groq", "gemini": "Google Gemini"}


@dataclass(frozen=True)
class AISettings:
    provider: str
    api_key: str | None
    base_url: str
    model: str
    timeout_seconds: float
    reasoning: bool

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


def _first(cfg, *names):
    for n in names:
        v = (cfg.get(n) or "").strip() if isinstance(cfg.get(n), str) else cfg.get(n)
        if v:
            return v
    return None


def get_settings() -> AISettings:
    cfg = current_app.config
    provider = (_first(cfg, "AI_PROVIDER") or "nvidia").lower()
    if provider not in PROVIDERS:
        provider = "nvidia"
    base, model = PROVIDERS[provider]
    nvidia = provider == "nvidia"
    # The NVIDIA_* names are only read for NVIDIA, so a leftover NVIDIA URL can't point
    # another provider's key at NVIDIA.
    return AISettings(
        provider=provider,
        api_key=_first(cfg, "AI_API_KEY", *(["NVIDIA_API_KEY"] if nvidia else [])),
        base_url=(_first(cfg, "AI_BASE_URL", *(["NVIDIA_BASE_URL"] if nvidia else [])) or base).rstrip("/"),
        model=(_first(cfg, "AI_MODEL", *(["NVIDIA_NEMOTRON_MODEL"] if nvidia else [])) or model).strip(),
        timeout_seconds=float(_first(cfg, "AI_TIMEOUT_SECONDS", "NVIDIA_TIMEOUT_SECONDS") or 60),
        reasoning=bool(cfg.get("NVIDIA_NEMOTRON_REASONING")),
    )
