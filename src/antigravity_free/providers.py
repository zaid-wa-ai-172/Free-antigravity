"""Chat Completions backends using your keys or local models."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    base_url: str
    key_env: Optional[str]
    docs: str
    models: tuple = ()
    local: bool = False
    notes: str = ""


PROVIDERS = {
    p.id: p
    for p in (
        Provider(
            id="ollama",
            label="Ollama (local)",
            base_url="http://localhost:11434/v1",
            key_env=None,
            docs="https://ollama.com/",
            models=("qwen3-coder:30b", "qwen2.5-coder:14b", "llama3.1:8b"),
            local=True,
            notes="Start with `ollama serve` and `ollama pull <model>`. Tool calling "
            "needs a model that supports it.",
        ),
        Provider(
            id="lmstudio",
            label="LM Studio (local)",
            base_url="http://localhost:1234/v1",
            key_env=None,
            docs="https://lmstudio.ai/docs/app/api",
            models=("qwen/qwen3-coder-30b",),
            local=True,
            notes="Start the LM Studio local server and load a tool-capable model.",
        ),
        Provider(
            id="llamacpp",
            label="llama.cpp server (local)",
            base_url="http://localhost:8080/v1",
            key_env=None,
            docs="https://github.com/ggml-org/llama.cpp",
            models=("local-model",),
            local=True,
            notes="Run `llama-server -m model.gguf --port 8080 -c 32768`.",
        ),
        Provider(
            id="groq",
            label="Groq",
            base_url="https://api.groq.com/openai/v1",
            key_env="GROQ_API_KEY",
            docs="https://console.groq.com/keys",
            models=("llama-3.3-70b-versatile", "qwen/qwen3-32b"),
            notes="Free tier with per-minute limits. Very fast, smaller context.",
        ),
        Provider(
            id="cerebras",
            label="Cerebras",
            base_url="https://api.cerebras.ai/v1",
            key_env="CEREBRAS_API_KEY",
            docs="https://cloud.cerebras.ai/",
            models=("qwen-3-coder-480b", "gpt-oss-120b"),
            notes="Free tier, fast inference, per-day token limits.",
        ),
        Provider(
            id="nvidia_nim",
            label="NVIDIA NIM",
            base_url="https://integrate.api.nvidia.com/v1",
            key_env="NVIDIA_NIM_API_KEY",
            docs="https://build.nvidia.com/settings/api-keys",
            models=("qwen/qwen3-coder-480b-a35b-instruct",),
            notes="Free developer credits on build.nvidia.com.",
        ),
        Provider(
            id="openrouter",
            label="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            key_env="OPENROUTER_API_KEY",
            docs="https://openrouter.ai/keys",
            models=("qwen/qwen3-coder:free", "deepseek/deepseek-chat-v3:free"),
            notes="Aggregator. Models with a `:free` suffix cost nothing but are "
            "rate limited and can disappear.",
        ),
        Provider(
            id="gemini",
            label="Google AI Studio (Gemini)",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            key_env="GEMINI_API_KEY",
            docs="https://aistudio.google.com/apikey",
            models=("gemini-2.5-flash", "gemini-2.5-pro"),
            notes="Google's OpenAI-compatible endpoint. Free tier per project.",
        ),
        Provider(
            id="mistral",
            label="Mistral",
            base_url="https://api.mistral.ai/v1",
            key_env="MISTRAL_API_KEY",
            docs="https://console.mistral.ai/",
            models=("devstral-small-latest", "mistral-small-latest"),
            notes="Free experimentation tier on the La Plateforme plan.",
        ),
        Provider(
            id="custom",
            label="Any OpenAI-compatible endpoint",
            base_url="http://localhost:8000/v1",
            key_env=None,
            docs="",
            models=(),
            notes="Set --upstream yourself, plus --key-env if the gateway needs a "
            "key. vLLM, LiteLLM, a company gateway, anything speaking "
            "/v1/chat/completions.",
        ),
    )
}


def get(provider_id):
    try:
        return PROVIDERS[provider_id]
    except KeyError:
        raise KeyError(
            "unknown provider %r; known: %s"
            % (provider_id, ", ".join(sorted(PROVIDERS)))
        ) from None


def split_model_slug(model):
    """Split a `provider/model` slug when the prefix names a known provider."""
    if not model:
        return None, model
    head, sep, rest = model.partition("/")
    if sep and head in PROVIDERS and rest:
        return head, rest
    return None, model



def client_env(key_env: Optional[str]) -> dict:
    """Keep upstream credentials out of the launched agent and its tools."""
    env = dict(os.environ)
    for provider in PROVIDERS.values():
        if provider.key_env:
            env.pop(provider.key_env, None)
    if key_env:
        env.pop(key_env, None)
    return env
