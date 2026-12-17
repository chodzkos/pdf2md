"""Wspólne metadane providerów LLM."""

from __future__ import annotations

from typing import Any

SDK_PACKAGES: dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "gemini": "google-genai",
}

#: Nazwy dostawców (flaga ``--llm``, profile) → klucz dostawcy. ``local`` jest OSTATNI:
#: ``normalize_provider_key`` dopasowuje podciągi w tej kolejności, więc nazwa zawierająca
#: także inną nazwę (np. „Local Gemini”) zostaje przy tamtym dostawcy.
PROVIDER_ALIASES: dict[str, str] = {
    "ollama": "ollama",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "openai": "openai",
    "gpt": "openai",
    "gemini": "gemini",
    "google": "gemini",
    "local": "local",
}

PROVIDER_MODEL_FIELDS: dict[str, str] = {
    "ollama": "ollama_model",
    "anthropic": "anthropic_model",
    "openai": "openai_model",
    "gemini": "gemini_model",
    "local": "local_llm_model",
}


def normalize_provider_key(name: str) -> str:
    normalized = name.lower().replace(" ", "").replace("-", "").replace("_", "")
    for alias, provider_key in PROVIDER_ALIASES.items():
        if alias in normalized:
            return provider_key
    return normalized


def provider_key_of(provider: Any) -> str:
    """Klucz dostawcy: jawny atrybut ``key`` albo klucz wyprowadzony z nazwy wyświetlanej.

    Jawny klucz ma dostawca, którego nazwa wyświetlana zawiera nazwę innego dostawcy
    (lokalny endpoint „zgodny z OpenAI” nie może być rozpoznany jako ``openai``).
    """
    explicit = getattr(provider, "key", "")
    if isinstance(explicit, str) and explicit:
        return explicit
    return normalize_provider_key(str(provider.name))


def sdk_package_for_provider(provider: str) -> str:
    return SDK_PACKAGES[normalize_provider_key(provider)]


def missing_sdk_message(provider: str) -> str:
    package = sdk_package_for_provider(provider)
    return f"{package} nie jest zainstalowany. Uruchom: uv sync --extra llm"
