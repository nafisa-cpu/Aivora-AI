from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.database.session import init_db
from app.routes import (
    auth,
    chat,
    conversations,
    documents,
    files,
    images,
    memories,
    research,
    settings as settings_routes,
    system,
    voice,
)


def _configure_logging(level_name: str) -> logging.Logger:
    level = getattr(logging, (level_name or "INFO").upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    # Prevent HTTP client INFO logs from printing external URLs / Cloudflare account IDs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return logging.getLogger("aivora")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = get_settings()
    logger = _configure_logging(cfg.LOG_LEVEL)
    # Fail fast in production if SECRET_KEY is missing or weak
    _ = cfg.effective_secret_key
    init_db()
    logger.info(
        "AIVORA started (env=%s, provider=%s)",
        cfg.APP_ENV,
        cfg.AI_PROVIDER,
    )
    yield


def create_app() -> FastAPI:
    cfg = get_settings()
    logger = _configure_logging(cfg.LOG_LEVEL)

    app = FastAPI(
        title="AIVORA API",
        description="Think Beyond. Ask Aivora. Dual-mode standalone AI assistant backend.",
        version="1.1.0",
        docs_url="/docs" if cfg.docs_enabled else None,
        redoc_url="/redoc" if cfg.docs_enabled else None,
        openapi_url="/openapi.json" if cfg.docs_enabled else None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if cfg.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred."},
        )

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "app": "AIVORA",
            "env": cfg.APP_ENV,
            "ai_provider": cfg.AI_PROVIDER,
        }

    app.include_router(system.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(conversations.router, prefix="/api")
    app.include_router(chat.router, prefix="/api")
    app.include_router(documents.router, prefix="/api")
    app.include_router(files.router, prefix="/api")
    app.include_router(images.router, prefix="/api")
    app.include_router(memories.router, prefix="/api")
    app.include_router(research.router, prefix="/api")
    app.include_router(settings_routes.router, prefix="/api")
    app.include_router(voice.router, prefix="/api")

    return app


app = create_app()
