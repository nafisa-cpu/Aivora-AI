from typing import Optional
from app.ai.base_provider import BaseAIProvider, ProviderError
from app.ai.gemini_provider import GeminiProvider
from app.config import get_settings

_GEMINI_SINGLETON: Optional[GeminiProvider] = None
_GEMINI_SINGLETON_KEY: tuple[str, int] | None = None


def _get_gemini_provider() -> GeminiProvider:
    global _GEMINI_SINGLETON, _GEMINI_SINGLETON_KEY
    settings = get_settings()
    sig = (settings.GEMINI_API_KEY.strip(), int(settings.GEMINI_TIMEOUT_SECONDS))
    if _GEMINI_SINGLETON is None or _GEMINI_SINGLETON_KEY != sig:
        _GEMINI_SINGLETON = GeminiProvider()
        _GEMINI_SINGLETON_KEY = sig
    return _GEMINI_SINGLETON


def get_active_provider(override_provider: Optional[str] = None) -> BaseAIProvider:
    """Return the Google Gemini backend provider. Local/Ollama fallbacks are disabled."""
    settings = get_settings()
    provider_key = (override_provider or settings.AI_PROVIDER or "gemini").strip().lower()
    if provider_key != "gemini":
        raise ProviderError(
            f"Unsupported AI provider '{provider_key}'. AIVORA uses Google Gemini exclusively."
        )
    return _get_gemini_provider()


def get_effective_default_model(_override_provider: Optional[str] = None) -> str:
    return get_settings().effective_gemini_model
