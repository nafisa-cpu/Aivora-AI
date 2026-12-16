"""Stage 1 foundation tests: secrets bootstrap, Postgres normalization, async bridge, ORM & AppTest."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.async_bridge import AsyncLoopBridge, iter_async_stream, run_async
from core.bootstrap import (
    BACKEND_ROOT,
    bootstrap_runtime,
    normalize_database_url,
)


def test_postgres_url_normalization():
    assert (
        normalize_database_url("postgres://user:pass@db.example.com:5432/aivora?sslmode=require")
        == "postgresql+psycopg://user:pass@db.example.com:5432/aivora?sslmode=require"
    )
    assert (
        normalize_database_url("postgresql://user:pass@localhost:5432/aivora")
        == "postgresql+psycopg://user:pass@localhost:5432/aivora"
    )
    assert (
        normalize_database_url("postgresql+psycopg2://user:pass@localhost/aivora")
        == "postgresql+psycopg://user:pass@localhost/aivora"
    )
    assert normalize_database_url("sqlite:///./local.db") == "sqlite:///./local.db"


def test_async_bridge_persistent_loop_and_streaming():
    bridge = AsyncLoopBridge()
    try:
        loops_seen = []

        async def grab_loop():
            loops_seen.append(asyncio.get_running_loop())
            await asyncio.sleep(0.01)
            return len(loops_seen)

        assert bridge.run(grab_loop()) == 1
        assert bridge.run(grab_loop()) == 2
        assert loops_seen[0] is loops_seen[1]

        async def gen_tokens():
            for tok in ("Think ", "Beyond. ", "Ask Aivora."):
                await asyncio.sleep(0.005)
                yield tok

        collected = "".join(bridge.iter_async(gen_tokens()))
        assert collected == "Think Beyond. Ask Aivora."

        # Verify global convenience helpers & reused httpx.AsyncClient across calls
        async def fetch_with_shared_client():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"ok": True}))
            ) as client:
                r = await client.get("https://example.invalid/ping")
                return r.json()

        assert run_async(fetch_with_shared_client()) == {"ok": True}

        async def gen_more():
            yield "A"
            yield "B"

        assert list(iter_async_stream(gen_more())) == ["A", "B"]
    finally:
        bridge.close()


def test_bootstrap_secrets_isolation_and_sqlite_roundtrip(tmp_path, monkeypatch):
    data_dir = tmp_path / "st_data"
    upload_dir = tmp_path / "st_uploads"
    db_file = data_dir / "foundation_test.db"

    fake_secret = "AIzaSyStage1SecretNeverExpose123456"
    status = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "production",
            "SECRET_KEY": "replace_with_a_long_random_secret_key_min_32_chars",
            "GEMINI_API_KEY": fake_secret,
            "CLOUDFLARE_ACCOUNT_ID": "cf_acct_stage1",
            "CLOUDFLARE_API_TOKEN": "cf_tok_stage1",
            "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "DATA_DIR": str(data_dir),
            "UPLOAD_DIR": str(upload_dir),
        },
    )

    assert status["storage_backend"] == "sqlite"
    assert status["database_ready"] is True
    assert status["gemini_configured"] is True
    assert status["cloudflare_configured"] is True
    assert status["secrets_source"] == "streamlit_secrets"
    assert fake_secret not in str(status)
    assert "cf_tok_stage1" not in str(status)
    assert (data_dir / ".dev_secret").exists()
    assert str(BACKEND_ROOT) in sys.path

    # Confirm SQLAlchemy tables initialized and reusable ORM models work
    from app.database.session import SessionLocal
    from app.models.entities import Conversation, User
    from app.security.auth import hash_password, verify_password

    with SessionLocal() as db:
        u = User(
            username="st_stage1_user",
            email="st1@example.com",
            full_name="Stage One",
            password_hash=hash_password("StrongPass123!"),
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        assert verify_password("StrongPass123!", u.password_hash)

        c = Conversation(user_id=u.id, title="Stage 1 Test Conv")
        db.add(c)
        db.commit()
        db.refresh(c)
        assert db.query(Conversation).filter(Conversation.user_id == u.id).count() == 1


def test_bootstrap_handles_unreachable_postgres_gracefully(tmp_path, monkeypatch):
    data_dir = tmp_path / "pg_data"
    upload_dir = tmp_path / "pg_uploads"

    status = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "production",
            "SECRET_KEY": "a_strong_32_plus_char_test_secret_key_for_pg",
            "DATABASE_URL": "postgres://pguser:SuperSecretPass99@127.0.0.1:59999/aivora_missing?sslmode=disable",
            "DATA_DIR": str(data_dir),
            "UPLOAD_DIR": str(upload_dir),
        },
    )
    assert status["storage_backend"] == "postgresql"
    assert status["database_ready"] is False
    assert "SuperSecretPass99" not in status["database_error"]


def test_streamlit_app_renders_cleanly_with_apptest(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    data_dir = tmp_path / "app_data"
    upload_dir = tmp_path / "app_uploads"
    db_file = data_dir / "apptest.db"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("GEMINI_API_KEY", "your_key_here")

    import app.ai.gemini_provider as gemini_mod

    async def fake_check(self, model_name, force_refresh=False):
        return {
            "provider": "gemini",
            "state": "connected",
            "status_color": "green",
            "gemini_available": True,
            "configured_model": model_name,
            "message": f"Google Gemini API connected ({model_name}).",
            "installed_models": [SimpleNamespace(id=model_name)],
        }

    monkeypatch.setattr(gemini_mod.GeminiProvider, "check_connection", fake_check)

    at = AppTest.from_file(str(APP_DIR / "app.py"), default_timeout=15)
    at.run()
    assert not at.exception
    assert any("Hello! I'm Aivora." in m.value for m in at.markdown)
    assert any("Gemini Ready" in s.value for s in at.sidebar.success)
