"""Cloud providers and API-key format detection.

LocalForge talks to any OpenAI-compatible chat provider. The only thing that
varies per provider is the API base URL, and the API key format is a hint
about which provider the key belongs to.

The rules that matter:

* ``sk-or-`` keys belong to OpenRouter -> ``https://openrouter.ai/api/v1``
* ``sk-`` keys are OpenAI-style, but the prefix is shared by many providers,
  so it is only a *guess* (the default URL is OpenAI's)
* every other format (Anthropic, Groq, Google, self-hosted gateways, random
  strings) is still accepted: the key is forwarded verbatim as
  ``Authorization: Bearer <key>`` and the user supplies the base URL

A key is never rewritten, never trimmed of meaningful characters and never
guessed into existence - an unknown key simply means "the user must tell us
where the provider lives".
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible provider."""

    id: str
    label: str
    base_url: str
    prefixes: tuple[str, ...] = ()
    guess: bool = False
    note: str = ""

    def matches(self, api_key: str) -> bool:
        key = str(api_key or "").strip().lower()
        if not key or not self.prefixes:
            return False
        return any(key.startswith(prefix.lower()) for prefix in self.prefixes)


# Ordered from the most specific key format to the least specific one, so the
# first match wins. ``sk-or-`` has to be checked before the generic ``sk-``.
PROVIDERS: tuple[Provider, ...] = (
    Provider(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        ("sk-or-",),
        note="OpenRouter routes to hundreds of upstream models.",
    ),
    Provider(
        "anthropic",
        "Anthropic (OpenAI-compatible endpoint)",
        "https://api.anthropic.com/v1",
        ("sk-ant-",),
    ),
    Provider(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        ("gsk_",),
    ),
    Provider(
        "cerebras",
        "Cerebras",
        "https://api.cerebras.ai/v1",
        ("csk-",),
    ),
    Provider(
        "nvidia",
        "NVIDIA NIM",
        "https://integrate.api.nvidia.com/v1",
        ("nvapi-",),
    ),
    Provider(
        "xai",
        "xAI (Grok)",
        "https://api.x.ai/v1",
        ("xai-",),
    ),
    Provider(
        "siliconflow",
        "SiliconFlow",
        "https://api.siliconflow.cn/v1",
        ("sf-",),
    ),
    Provider(
        "google",
        "Google Gemini (OpenAI-compatible endpoint)",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        ("aiza",),
    ),
    Provider(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        ("sk-proj-", "sk-svcacct-", "sk-admin-"),
    ),
    Provider(
        "sk-generic",
        "OpenAI-style key (sk-)",
        "https://api.openai.com/v1",
        ("sk-",),
        guess=True,
        note="Many providers reuse the sk- prefix, so this URL is a best guess.",
    ),
    Provider(
        "mistral",
        "Mistral",
        "https://api.mistral.ai/v1",
    ),
    Provider(
        "together",
        "Together AI",
        "https://api.together.xyz/v1",
    ),
    Provider(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com/v1",
    ),
    Provider(
        "fireworks",
        "Fireworks AI",
        "https://api.fireworks.ai/inference/v1",
    ),
    Provider(
        "perplexity",
        "Perplexity",
        "https://api.perplexity.ai",
    ),
    Provider(
        "moonshot",
        "Moonshot (Kimi)",
        "https://api.moonshot.cn/v1",
    ),
    Provider(
        "custom",
        "Custom provider (type the URL)",
        "",
        note="Any OpenAI-compatible endpoint. The key is sent unchanged.",
    ),
)

# The provider used when the key format says nothing useful.
CUSTOM_PROVIDER_ID = "custom"

# Every base URL LocalForge knows, used to tell "the app filled this in" from
# "the user typed this in".
PRESET_BASE_URLS: frozenset[str] = frozenset(
    p.base_url.rstrip("/").lower() for p in PROVIDERS if p.base_url
)

_BY_ID: dict[str, Provider] = {p.id: p for p in PROVIDERS}


def provider_by_id(provider_id: str) -> Provider | None:
    """The provider with that id, or None when the id is unknown."""
    return _BY_ID.get(str(provider_id or "").strip().lower())


def detect_provider(api_key: str) -> Provider | None:
    """The provider an API key most likely belongs to.

    Returns ``None`` for an empty key and for a key whose format matches no
    known provider - an unknown key is still perfectly usable, the user just
    has to name the base URL.
    """
    key = str(api_key or "").strip()
    if not key:
        return None
    for provider in PROVIDERS:
        if provider.matches(key):
            return provider
    return None


def base_url_for_key(api_key: str) -> str:
    """The default base URL for an API key, or "" when the format is unknown."""
    provider = detect_provider(api_key)
    if provider is None:
        return ""
    return provider.base_url


def describe_key(api_key: str) -> str:
    """A short human line about the key format, for the settings tab."""
    key = str(api_key or "").strip()
    if not key:
        return "No API key yet - the provider URL is used as typed."
    provider = detect_provider(key)
    if provider is None:
        return (
            "Unknown key format - LocalForge sends it unchanged. "
            "Type the provider's API base URL below."
        )
    if provider.guess:
        return f"{provider.label} - {provider.note}"
    return f"{provider.label} key detected."


def known_prefixes() -> list[str]:
    """Every key prefix LocalForge can recognise, longest first."""
    prefixes = {prefix for p in PROVIDERS for prefix in p.prefixes}
    return sorted(prefixes, key=len, reverse=True)
