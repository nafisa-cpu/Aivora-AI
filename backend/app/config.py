from functools import lru_cache
from pathlib import Path
import secrets
from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "AIVORA"
    APP_ENV: str = "development"  # development | production
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    LOG_LEVEL: str = "INFO"
    ENABLE_API_DOCS: Optional[bool] = None

    SECRET_KEY: str = ""
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    DATABASE_URL: str = f"sqlite:///{(BASE_DIR / 'data' / 'aivora.db').as_posix()}"

    # Text AI Provider: Google Gemini only
    AI_PROVIDER: str = "gemini"

    # Google Gemini Developer API (Text conversations, RAG, Vision)
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.1-flash-lite"
    GEMINI_FALLBACK_MODELS: str = "gemini-3.5-flash-lite"
    GEMINI_TIMEOUT_SECONDS: int = 20

    # Cloudflare Workers AI (Image generation & editing only)
    CLOUDFLARE_ACCOUNT_ID: str = ""
    CLOUDFLARE_API_TOKEN: str = ""
    CLOUDFLARE_IMAGE_MODEL: str = "@cf/black-forest-labs/flux-1-schnell"
    CLOUDFLARE_IMAGE_EDIT_MODEL: str = "@cf/black-forest-labs/flux-2-klein-4b"
    CLOUDFLARE_TIMEOUT_SECONDS: int = 60

    EMBEDDING_MODEL: str = "all-MiniLM-L6-v2"
    EMBEDDING_AUTO_DOWNLOAD: bool = False

    UPLOAD_DIR: str = str((BASE_DIR.parent / "uploads").resolve())
    DATA_DIR: str = str((BASE_DIR / "data").resolve())
    MAX_UPLOAD_SIZE_MB: int = 20

    WEB_SEARCH_PROVIDER: str = "duckduckgo"
    SEARXNG_URL: str = ""
    WEB_RESEARCH_TIMEOUT: int = 15

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 90

    @property
    def is_production(self) -> bool:
        return (self.APP_ENV or "development").strip().lower() == "production"

    @property
    def docs_enabled(self) -> bool:
        if self.ENABLE_API_DOCS is not None:
            return self.ENABLE_API_DOCS
        return not self.is_production

    @property
    def effective_gemini_model(self) -> str:
        return (self.GEMINI_MODEL or "gemini-3.1-flash-lite").strip()

    @property
    def effective_gemini_fallbacks(self) -> List[str]:
        return [m.strip() for m in (self.GEMINI_FALLBACK_MODELS or "").split(",") if m.strip()]

    @property
    def effective_cloudflare_image_model(self) -> str:
        return (self.CLOUDFLARE_IMAGE_MODEL or "@cf/black-forest-labs/flux-1-schnell").strip()

    @property
    def effective_cloudflare_image_edit_model(self) -> str:
        return (self.CLOUDFLARE_IMAGE_EDIT_MODEL or "@cf/black-forest-labs/flux-2-klein-4b").strip()

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def effective_secret_key(self) -> str:
        raw = (self.SECRET_KEY or "").strip()
        is_placeholder = raw in ("", "change-me-to-a-long-random-secret-key", "REPLACE_WITH_LONG_RANDOM_SECRET")
        if self.is_production:
            if is_placeholder or len(raw) < 32:
                raise RuntimeError(
                    "Production startup blocked: set a strong SECRET_KEY (>= 32 characters) in environment configuration."
                )
            return raw
        if not is_placeholder:
            return raw
        # Persist a development-only secret inside DATA_DIR so guest sessions and JWTs
        # remain valid across local server restarts instead of causing stale-user 404s.
        try:
            secret_file = Path(self.DATA_DIR) / ".dev_secret"
            secret_file.parent.mkdir(parents=True, exist_ok=True)
            if secret_file.exists():
                persisted = secret_file.read_text(encoding="utf-8").strip()
                if len(persisted) >= 32:
                    return persisted
            generated = secrets.token_urlsafe(48)
            secret_file.write_text(generated, encoding="utf-8")
            return generated
        except Exception:
            return _DEV_EPHEMERAL_SECRET


_DEV_EPHEMERAL_SECRET = secrets.token_urlsafe(48)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    Path(settings.DATA_DIR).mkdir(parents=True, exist_ok=True)
    Path(settings.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    return settings
