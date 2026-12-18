"""Bootstrap and configuration adapter bridging Streamlit secrets and AIVORA backend services."""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import threading
from typing import Any, Optional
from urllib.parse import quote_plus

logger = logging.getLogger("aivora.streamlit.bootstrap")

STREAMLIT_APP_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = STREAMLIT_APP_DIR.parent
BACKEND_ROOT = PROJECT_ROOT / "backend"

_PLACEHOLDERS = {
    "",
    "your_key_here",
    "your_google_ai_studio_api_key_here",
    "your_cloudflare_account_id",
    "your-cloudflare-account-id",
    "your_cloudflare_api_token",
    "your-cloudflare-api-token",
    "changeme",
    "change-me-to-a-long-random-secret-key",
    "replace-with-a-long-random-secret",
    "replace_with_long_random_secret",
    "replace_with_a_long_random_secret_key_min_32_chars",
    "replace_me",
}

_MANAGED_ENV_KEYS = (
    "APP_ENV",
    "SECRET_KEY",
    "ACCESS_TOKEN_EXPIRE_MINUTES",
    "AI_PROVIDER",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_FALLBACK_MODELS",
    "GEMINI_TIMEOUT_SECONDS",
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_API_TOKEN",
    "CLOUDFLARE_IMAGE_MODEL",
    "CLOUDFLARE_IMAGE_EDIT_MODEL",
    "CLOUDFLARE_TIMEOUT_SECONDS",
    "DATABASE_URL",
    "EMBEDDING_MODEL",
    "EMBEDDING_AUTO_DOWNLOAD",
    "UPLOAD_DIR",
    "DATA_DIR",
    "MAX_UPLOAD_SIZE_MB",
    "WEB_SEARCH_PROVIDER",
    "SEARXNG_URL",
    "WEB_RESEARCH_TIMEOUT",
    "RATE_LIMIT_REQUESTS_PER_MINUTE",
    "LOG_LEVEL",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_STORAGE_BUCKET",
)

_BOOTSTRAP_LOCK = threading.Lock()
_CACHED_STATUS: Optional[dict[str, Any]] = None
_LAST_RUNTIME_FINGERPRINT: Optional[str] = None
_LAST_SECRETS_SOURCE: str = "env_or_local_dotenv"

_MANAGED_ENV_LOOKUP = {k.upper(): k for k in _MANAGED_ENV_KEYS}

_TOP_LEVEL_KEY_ALIASES = {
    "CF_ACCOUNT_ID": "CLOUDFLARE_ACCOUNT_ID",
    "CF_API_TOKEN": "CLOUDFLARE_API_TOKEN",
    "CLOUDFLARE_TOKEN": "CLOUDFLARE_API_TOKEN",
}

_SECTION_KEY_ALIASES: dict[str, dict[str, str]] = {
    "cloudflare": {
        "ACCOUNT_ID": "CLOUDFLARE_ACCOUNT_ID",
        "CF_ACCOUNT_ID": "CLOUDFLARE_ACCOUNT_ID",
        "CLOUDFLARE_ACCOUNT_ID": "CLOUDFLARE_ACCOUNT_ID",
        "API_TOKEN": "CLOUDFLARE_API_TOKEN",
        "TOKEN": "CLOUDFLARE_API_TOKEN",
        "CF_API_TOKEN": "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_API_TOKEN": "CLOUDFLARE_API_TOKEN",
        "IMAGE_MODEL": "CLOUDFLARE_IMAGE_MODEL",
        "CLOUDFLARE_IMAGE_MODEL": "CLOUDFLARE_IMAGE_MODEL",
        "EDIT_MODEL": "CLOUDFLARE_IMAGE_EDIT_MODEL",
        "IMAGE_EDIT_MODEL": "CLOUDFLARE_IMAGE_EDIT_MODEL",
        "CLOUDFLARE_IMAGE_EDIT_MODEL": "CLOUDFLARE_IMAGE_EDIT_MODEL",
        "TIMEOUT": "CLOUDFLARE_TIMEOUT_SECONDS",
        "TIMEOUT_SECONDS": "CLOUDFLARE_TIMEOUT_SECONDS",
        "CLOUDFLARE_TIMEOUT_SECONDS": "CLOUDFLARE_TIMEOUT_SECONDS",
    },
    "gemini": {
        "API_KEY": "GEMINI_API_KEY",
        "GEMINI_API_KEY": "GEMINI_API_KEY",
        "MODEL": "GEMINI_MODEL",
        "GEMINI_MODEL": "GEMINI_MODEL",
        "FALLBACK_MODELS": "GEMINI_FALLBACK_MODELS",
        "GEMINI_FALLBACK_MODELS": "GEMINI_FALLBACK_MODELS",
        "TIMEOUT": "GEMINI_TIMEOUT_SECONDS",
        "TIMEOUT_SECONDS": "GEMINI_TIMEOUT_SECONDS",
        "GEMINI_TIMEOUT_SECONDS": "GEMINI_TIMEOUT_SECONDS",
    },
    "supabase": {
        "URL": "SUPABASE_URL",
        "SUPABASE_URL": "SUPABASE_URL",
        "SERVICE_ROLE_KEY": "SUPABASE_SERVICE_ROLE_KEY",
        "KEY": "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_SERVICE_ROLE_KEY": "SUPABASE_SERVICE_ROLE_KEY",
        "STORAGE_BUCKET": "SUPABASE_STORAGE_BUCKET",
        "BUCKET": "SUPABASE_STORAGE_BUCKET",
        "SUPABASE_STORAGE_BUCKET": "SUPABASE_STORAGE_BUCKET",
    },
}


def ensure_backend_path() -> Path:
    """Ensure `AIVORA/backend` is importable as `app.*` without modifying backend files."""
    backend_str = str(BACKEND_ROOT)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)
    return BACKEND_ROOT


def normalize_database_url(raw_url: str) -> str:
    """Normalize Postgres/PostgreSQL URLs for SQLAlchemy + psycopg3 compatibility."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql+psycopg2://"):
        url = "postgresql+psycopg://" + url[len("postgresql+psycopg2://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def _sanitize_db_error(msg: str) -> str:
    """Strip any embedded username:password@ credentials from database error strings."""
    return re.sub(r"://([^:@/\s]+):([^@/\s]+)@", r"://[REDACTED]@", str(msg or ""))[:220]


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            k = key.strip()
            v = val.strip()
            if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                v = v[1:-1]
            if k:
                values[k] = v
    except Exception:
        pass
    return values


def _read_streamlit_secrets() -> dict[str, Any]:
    """Safely load st.secrets without raising if secrets.toml is absent."""
    try:
        import streamlit as st

        raw = st.secrets
        if hasattr(raw, "to_dict"):
            data = raw.to_dict()
            if isinstance(data, dict):
                return data
        return {k: raw[k] for k in raw.keys()}
    except Exception:
        return {}


def _is_configured_value(val: Optional[str]) -> bool:
    cleaned = (val or "").strip()
    return bool(cleaned) and cleaned.lower() not in _PLACEHOLDERS


def _flatten_secrets_dict(raw_secrets: dict[str, Any]) -> dict[str, Any]:
    """
    Normalize flat keys, case-insensitive keys, common aliases, and nested TOML tables
    ([cloudflare], [gemini], [supabase], [secrets], [env], [default]) from st.secrets.
    """
    flat: dict[str, Any] = {}
    if not isinstance(raw_secrets, dict):
        return flat

    # Pass 1: nested tables first so explicit top-level keys take precedence if both exist
    for section_key, section_val in raw_secrets.items():
        if not isinstance(section_val, dict):
            continue
        sec_lower = str(section_key).strip().lower()
        if sec_lower in ("postgres", "postgresql"):
            flat[sec_lower] = dict(section_val)
            continue

        sec_aliases = _SECTION_KEY_ALIASES.get(sec_lower, {})
        for sub_k, sub_v in section_val.items():
            if not isinstance(sub_v, (str, int, float, bool)):
                continue
            up = str(sub_k).strip().upper()
            target = (
                sec_aliases.get(up)
                or _MANAGED_ENV_LOOKUP.get(up)
                or _TOP_LEVEL_KEY_ALIASES.get(up)
            )
            if target:
                sval = str(sub_v).strip()
                if sval or target not in flat:
                    flat[target] = sval

    # Pass 2: top-level keys (exact/case-insensitive managed keys + aliases)
    for k, v in raw_secrets.items():
        if isinstance(v, dict):
            continue
        if not isinstance(v, (str, int, float, bool)):
            continue
        raw_k = str(k).strip()
        up = raw_k.upper()
        target = _MANAGED_ENV_LOOKUP.get(up) or _TOP_LEVEL_KEY_ALIASES.get(up) or raw_k
        sval = str(v).strip()
        # Preserve exact key too (for POSTGRES_HOST etc.)
        if sval or target not in flat:
            flat[target] = sval
        if raw_k != target and (sval or raw_k not in flat):
            flat[raw_k] = sval

    # Support GOOGLE_API_KEY fallback only when GEMINI_API_KEY is missing/placeholder
    if not _is_configured_value(str(flat.get("GEMINI_API_KEY") or "")):
        gk = str(raw_secrets.get("GOOGLE_API_KEY") or raw_secrets.get("google_api_key") or "").strip()
        if _is_configured_value(gk):
            flat["GEMINI_API_KEY"] = gk

    return flat


def _compute_runtime_fingerprint(st_secrets_flat: dict[str, Any]) -> str:
    h = hashlib.sha256()
    for k in _MANAGED_ENV_KEYS:
        h.update(f"S:{k}={st_secrets_flat.get(k, '')}\n".encode("utf-8", errors="ignore"))
        h.update(f"E:{k}={os.environ.get(k, '')}\n".encode("utf-8", errors="ignore"))
    return h.hexdigest()


def _build_postgres_url_from_parts(source: dict[str, Any]) -> str:
    pg_block = source.get("postgres") or source.get("postgresql")
    if isinstance(pg_block, dict):
        host = str(pg_block.get("host") or "").strip()
        user = str(pg_block.get("user") or pg_block.get("username") or "").strip()
        pwd = str(pg_block.get("password") or "")
        db = str(pg_block.get("database") or pg_block.get("dbname") or "postgres").strip()
        port = str(pg_block.get("port") or "5432").strip()
        sslmode = str(pg_block.get("sslmode") or "require").strip()
    else:
        host = str(source.get("POSTGRES_HOST") or "").strip()
        user = str(source.get("POSTGRES_USER") or "").strip()
        pwd = str(source.get("POSTGRES_PASSWORD") or "")
        db = str(source.get("POSTGRES_DB") or "postgres").strip()
        port = str(source.get("POSTGRES_PORT") or "5432").strip()
        sslmode = str(source.get("POSTGRES_SSLMODE") or "require").strip()

    if not (host and user):
        return ""
    auth = f"{quote_plus(user)}:{quote_plus(pwd)}" if pwd else quote_plus(user)
    suffix = f"?sslmode={quote_plus(sslmode)}" if sslmode else ""
    return f"postgresql+psycopg://{auth}@{host}:{port}/{db}{suffix}"


def _ensure_persisted_secret_key(data_dir: Path, candidate: str) -> str:
    cleaned = (candidate or "").strip()
    if cleaned and cleaned.lower() not in _PLACEHOLDERS and len(cleaned) >= 32:
        return cleaned
    secret_file = data_dir / ".dev_secret"
    data_dir.mkdir(parents=True, exist_ok=True)
    if secret_file.exists():
        persisted = secret_file.read_text(encoding="utf-8", errors="ignore").strip()
        if len(persisted) >= 32:
            return persisted
    generated = secrets.token_urlsafe(48)
    try:
        secret_file.write_text(generated, encoding="utf-8")
    except Exception:
        pass
    return generated


def configure_environment(secrets_override: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """
    Populate environment variables for AIVORA backend modules using priority order:
    1) Streamlit secrets (`st.secrets` or `secrets_override` in tests)
    2) Existing `os.environ`
    3) Local `.env` fallback (`streamlit_app/.env` then `backend/.env`)
    """
    ensure_backend_path()

    st_secrets_raw = dict(secrets_override) if secrets_override is not None else _read_streamlit_secrets()
    st_secrets = _flatten_secrets_dict(st_secrets_raw)
    local_env = {
        **_parse_dotenv(BACKEND_ROOT / ".env"),
        **_parse_dotenv(STREAMLIT_APP_DIR / ".env"),
    }

    merged: dict[str, Any] = {}
    for k, v in local_env.items():
        if v is not None:
            merged[k] = v.strip() if isinstance(v, str) else v
    for k, v in os.environ.items():
        if v is not None and v != "":
            merged[k] = v.strip() if isinstance(v, str) else v
    for k, v in st_secrets.items():
        if isinstance(v, (str, int, float, bool)):
            sval = str(v).strip()
            # In normal runtime (no explicit secrets_override), avoid letting a blank string
            # in a template overwrite an existing non-empty value from env/.env; explicit ""
            # in test overrides or cleared keys still applies cleanly.
            if sval or secrets_override is not None or k not in merged:
                merged[k] = sval
        elif isinstance(v, dict):
            merged[k] = dict(v)

    data_dir = Path(str(merged.get("DATA_DIR") or (STREAMLIT_APP_DIR / "data"))).resolve()
    upload_dir = Path(str(merged.get("UPLOAD_DIR") or (STREAMLIT_APP_DIR / "uploads"))).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    upload_dir.mkdir(parents=True, exist_ok=True)

    # Resolve database URL prioritizing PostgreSQL from secrets/env, with local SQLite fallback
    raw_db_url = str(merged.get("DATABASE_URL") or "").strip()
    if not raw_db_url:
        raw_db_url = _build_postgres_url_from_parts(merged)
    if not raw_db_url or raw_db_url.startswith("sqlite:///./data/"):
        raw_db_url = f"sqlite:///{(data_dir / 'aivora_streamlit.db').as_posix()}"
    normalized_db_url = normalize_database_url(raw_db_url)

    # Force lightweight embeddings without PyTorch download on Streamlit Cloud
    merged["EMBEDDING_AUTO_DOWNLOAD"] = str(merged.get("EMBEDDING_AUTO_DOWNLOAD") or "false")
    merged["AI_PROVIDER"] = "gemini"
    merged["DATA_DIR"] = str(data_dir)
    merged["UPLOAD_DIR"] = str(upload_dir)
    merged["DATABASE_URL"] = normalized_db_url
    merged["SECRET_KEY"] = _ensure_persisted_secret_key(data_dir, str(merged.get("SECRET_KEY") or ""))

    for key in _MANAGED_ENV_KEYS:
        if key in merged and isinstance(merged[key], str):
            os.environ[key] = merged[key]

    global _LAST_SECRETS_SOURCE
    _LAST_SECRETS_SOURCE = "streamlit_secrets" if bool(st_secrets) else "env_or_local_dotenv"

    return {
        "data_dir": str(data_dir),
        "upload_dir": str(upload_dir),
        "storage_backend": "postgresql" if normalized_db_url.startswith("postgresql") else "sqlite",
        "secrets_source": _LAST_SECRETS_SOURCE,
    }


def get_credential_diagnostics() -> dict[str, Any]:
    """Return safe boolean diagnostics for configured API keys/secrets without exposing any values."""
    ensure_backend_path()
    from app.config import get_settings

    settings = get_settings()
    gem_val = os.environ.get("GEMINI_API_KEY") or settings.GEMINI_API_KEY
    cf_id_val = os.environ.get("CLOUDFLARE_ACCOUNT_ID") or settings.CLOUDFLARE_ACCOUNT_ID
    cf_tok_val = os.environ.get("CLOUDFLARE_API_TOKEN") or settings.CLOUDFLARE_API_TOKEN
    db_val = (os.environ.get("DATABASE_URL") or settings.DATABASE_URL or "").strip().lower()

    gem_ok = _is_configured_value(gem_val)
    cf_id_ok = _is_configured_value(cf_id_val)
    cf_tok_ok = _is_configured_value(cf_tok_val)
    return {
        "gemini_api_key_configured": gem_ok,
        "cloudflare_account_id_configured": cf_id_ok,
        "cloudflare_api_token_configured": cf_tok_ok,
        "cloudflare_configured": cf_id_ok and cf_tok_ok,
        "database_url_configured": db_val.startswith("postgresql"),
        "secrets_source": _LAST_SECRETS_SOURCE,
    }


def ensure_cloudflare_credentials_loaded() -> dict[str, Any]:
    """
    Sync Cloudflare secrets from st.secrets into os.environ and refresh cached backend Settings
    if needed (e.g. after Secrets updates on Streamlit Community Cloud). Never logs secret values.
    """
    ensure_backend_path()
    from app.config import get_settings

    st_flat = _flatten_secrets_dict(_read_streamlit_secrets())
    changed = False
    cf_keys = (
        "CLOUDFLARE_ACCOUNT_ID",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_IMAGE_MODEL",
        "CLOUDFLARE_IMAGE_EDIT_MODEL",
        "CLOUDFLARE_TIMEOUT_SECONDS",
    )
    for k in cf_keys:
        val = str(st_flat.get(k) or "").strip()
        if val and os.environ.get(k, "") != val:
            os.environ[k] = val
            changed = True

    settings = get_settings()
    if (
        changed
        or (os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip() != (settings.CLOUDFLARE_ACCOUNT_ID or "").strip())
        or (os.environ.get("CLOUDFLARE_API_TOKEN", "").strip() != (settings.CLOUDFLARE_API_TOKEN or "").strip())
    ):
        get_settings.cache_clear()

    diag = get_credential_diagnostics()
    logger.info(
        "Credential check (source=%s): gemini=%s, cf_account_id=%s, cf_api_token=%s",
        diag["secrets_source"],
        diag["gemini_api_key_configured"],
        diag["cloudflare_account_id_configured"],
        diag["cloudflare_api_token_configured"],
    )
    return diag


def bootstrap_runtime(
    *,
    force_reload: bool = False,
    secrets_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Initialize settings, database engine/tables, and return non-secret health metadata."""
    global _CACHED_STATUS, _LAST_RUNTIME_FINGERPRINT
    with _BOOTSTRAP_LOCK:
        current_fp = (
            _compute_runtime_fingerprint(_flatten_secrets_dict(_read_streamlit_secrets()))
            if secrets_override is None
            else None
        )
        if (
            _CACHED_STATUS is not None
            and not force_reload
            and secrets_override is None
            and current_fp == _LAST_RUNTIME_FINGERPRINT
        ):
            return dict(_CACHED_STATUS)

        env_info = configure_environment(secrets_override=secrets_override)
        if secrets_override is None:
            _LAST_RUNTIME_FINGERPRINT = _compute_runtime_fingerprint(
                _flatten_secrets_dict(_read_streamlit_secrets())
            )

        from app.config import get_settings
        import app.ai.gemini_provider as gemini_mod
        import app.database.session as db_session

        get_settings.cache_clear()
        gemini_mod._clear_gemini_caches()

        settings = get_settings()
        current_engine_url = str(getattr(db_session.engine, "url", ""))
        desired_url = settings.DATABASE_URL
        if current_engine_url != desired_url:
            try:
                db_session.engine.dispose()
            except Exception:
                pass
            db_session.engine = db_session.build_engine(desired_url)
            db_session.SessionLocal.configure(bind=db_session.engine)

        database_ready = True
        database_error = ""
        try:
            # Register Streamlit persistent object blob model on Base before init_db()
            from services import object_storage as _obj_store  # noqa: F401

            db_session.init_db()
        except Exception as exc:
            database_ready = False
            database_error = _sanitize_db_error(str(exc))
            logger.warning("Database initialization failed (%s): %s", env_info["storage_backend"], database_error)

        from app.ai.embeddings import embedding_engine
        from app.services.image_generation import has_valid_cloudflare_credentials
        from services.object_storage import get_object_storage_mode

        gem_key = (settings.GEMINI_API_KEY or "").strip()
        gemini_configured = bool(gem_key) and gem_key.lower() not in _PLACEHOLDERS
        diagnostics = get_credential_diagnostics()
        logger.info(
            "AIVORA bootstrap ready (env=%s, source=%s, gemini=%s, cf_id=%s, cf_token=%s, db=%s)",
            settings.APP_ENV,
            env_info["secrets_source"],
            diagnostics["gemini_api_key_configured"],
            diagnostics["cloudflare_account_id_configured"],
            diagnostics["cloudflare_api_token_configured"],
            env_info["storage_backend"],
        )

        status = {
            "app_name": settings.APP_NAME,
            "app_env": settings.APP_ENV,
            "storage_backend": env_info["storage_backend"],
            "object_storage_mode": get_object_storage_mode(),
            "database_ready": database_ready,
            "database_error": database_error,
            "gemini_configured": gemini_configured,
            "gemini_model": settings.effective_gemini_model,
            "cloudflare_configured": has_valid_cloudflare_credentials(),
            "cloudflare_account_id_configured": diagnostics["cloudflare_account_id_configured"],
            "cloudflare_api_token_configured": diagnostics["cloudflare_api_token_configured"],
            "cloudflare_image_model": settings.effective_cloudflare_image_model,
            "cloudflare_edit_model": settings.effective_cloudflare_image_edit_model,
            "diagnostics": diagnostics,
            "embedding_mode": embedding_engine.mode,
            "web_search_provider": settings.WEB_SEARCH_PROVIDER,
            "secrets_source": env_info["secrets_source"],
            "data_dir": env_info["data_dir"],
            "upload_dir": env_info["upload_dir"],
        }
        if secrets_override is None:
            _CACHED_STATUS = dict(status)
        return status


def compile_postgres_ddl_check() -> dict[str, Any]:
    """Compile all SQLAlchemy Base tables and indexes using PostgreSQL psycopg dialect."""
    ensure_backend_path()
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable

    from app.database.session import Base
    import app.models.entities  # noqa: F401
    from services import object_storage as _obj_store  # noqa: F401

    dialect = postgresql.dialect()
    compiled_tables: list[str] = []
    compiled_indexes: list[str] = []
    for table in Base.metadata.sorted_tables:
        _ = str(CreateTable(table).compile(dialect=dialect))
        compiled_tables.append(table.name)
        for index in table.indexes:
            _ = str(CreateIndex(index).compile(dialect=dialect))
            compiled_indexes.append(index.name)
    return {
        "dialect": dialect.name,
        "driver": getattr(dialect, "driver", "psycopg"),
        "tables": compiled_tables,
        "indexes": compiled_indexes,
        "table_count": len(compiled_tables),
    }
