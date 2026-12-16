from typing import Optional
from fastapi import APIRouter, Query

from app.ai.base_provider import ProviderError
from app.ai.embeddings import embedding_engine
from app.ai.provider_manager import get_active_provider, get_effective_default_model
from app.config import get_settings
from app.services.image_generation import has_valid_cloudflare_credentials

router = APIRouter(prefix="/system", tags=["System"])


async def _collect_gemini_status(
    model: Optional[str],
    provider_override: Optional[str] = None,
    force_refresh: bool = False,
) -> dict:
    default_model = get_effective_default_model()
    target_model = (model or default_model).strip()
    try:
        provider = get_active_provider(provider_override)
        return await provider.check_connection(target_model, force_refresh=force_refresh)
    except ProviderError as exc:
        return {
            "provider": "gemini",
            "mode": "gemini",
            "state": "not_configured",
            "status_color": "red",
            "gemini_available": False,
            "configured_model": target_model,
            "model_ready": False,
            "installed_models": [],
            "message": str(exc),
            "instructions": [
                "Set GEMINI_API_KEY in AIVORA/backend/.env and restart the backend.",
            ],
        }


@router.get("/status")
async def get_system_status(
    model: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
):
    settings = get_settings()
    gemini_status = await _collect_gemini_status(model, provider, force_refresh=False)
    return {
        "app_name": settings.APP_NAME,
        "app_env": settings.APP_ENV,
        "ai_provider": "gemini",
        "ai_mode": "gemini",
        "status": "ok",
        "gemini_available": bool(gemini_status.get("gemini_available")),
        "default_model": get_effective_default_model(),
        "image_provider": "cloudflare",
        "image_configured": has_valid_cloudflare_credentials(),
        "default_image_model": settings.effective_cloudflare_image_model,
        "default_image_edit_model": settings.effective_cloudflare_image_edit_model,
        "gemini": gemini_status,
        "installed_models": gemini_status.get("installed_models", []),
        "embedding_mode": embedding_engine.mode,
        "web_search_provider": settings.WEB_SEARCH_PROVIDER,
    }


@router.get("/models")
async def get_models(
    model: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
):
    gemini_status = await _collect_gemini_status(model, provider, force_refresh=False)
    return {
        "ai_provider": "gemini",
        "ai_mode": "gemini",
        "installed_models": gemini_status.get("installed_models", []),
        "gemini": gemini_status,
    }


@router.post("/gemini/retry")
async def retry_gemini_connection(
    model: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
):
    settings = get_settings()
    gemini_status = await _collect_gemini_status(model, provider, force_refresh=True)
    return {
        "status": "ok",
        "app_env": settings.APP_ENV,
        "ai_provider": "gemini",
        "ai_mode": "gemini",
        "gemini_available": bool(gemini_status.get("gemini_available")),
        "default_model": get_effective_default_model(),
        "image_provider": "cloudflare",
        "image_configured": has_valid_cloudflare_credentials(),
        "default_image_model": settings.effective_cloudflare_image_model,
        "default_image_edit_model": settings.effective_cloudflare_image_edit_model,
        "gemini": gemini_status,
        "installed_models": gemini_status.get("installed_models", []),
    }
