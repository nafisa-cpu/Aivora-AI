"""Stage 4 tests: PostgreSQL DDL & URL normalization, persistent object storage (DB BLOB + Supabase mock), isolation, and AppTest."""

from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import sys

from PIL import Image
import pytest

APP_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = APP_DIR.parent / "backend"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(BACKEND_DIR) in sys.path:
    sys.path.remove(str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR))

from core.bootstrap import (
    _sanitize_db_error,
    bootstrap_runtime,
    compile_postgres_ddl_check,
    normalize_database_url,
)
from core.session_auth import delete_account, register_account
from services.chat_service import execute_document_turn, prepare_turn_messages
from services.store import create_conversation
from services.multimodal_service import (
    get_user_document_bytes,
    get_user_generated_file_bytes,
    get_user_image_bytes,
    save_uploaded_image,
    upload_user_document,
)
from services.object_storage import (
    StoredObjectBlob,
    get_object_storage_mode,
    load_persistent_object,
    save_persistent_object,
)


def _setup_stage4_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    upload_dir = tmp_path / "uploads"
    db_file = data_dir / "stage4_test.db"
    status = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "test",
            "SECRET_KEY": "stage4-test-secret-key-32chars-minimum!",
            "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "DATA_DIR": str(data_dir),
            "UPLOAD_DIR": str(upload_dir),
            "GEMINI_API_KEY": "test-gemini-placeholder-unused",
            "CLOUDFLARE_ACCOUNT_ID": "",
            "CLOUDFLARE_API_TOKEN": "",
            "SUPABASE_URL": "",
            "SUPABASE_SERVICE_ROLE_KEY": "",
            "WEB_SEARCH_PROVIDER": "duckduckgo",
            "EMBEDDING_AUTO_DOWNLOAD": "false",
        },
    )
    return status, data_dir, upload_dir


def test_postgresql_ddl_compilation_and_url_sanitization(tmp_path: Path):
    status, _data_dir, _upload_dir = _setup_stage4_env(tmp_path)
    assert status["database_ready"] is True

    ddl = compile_postgres_ddl_check()
    assert ddl["dialect"] == "postgresql"
    expected_tables = {
        "users",
        "user_sessions",
        "conversations",
        "messages",
        "uploaded_documents",
        "document_chunks",
        "memories",
        "user_settings",
        "uploaded_images",
        "generated_files",
        "aivora_object_blobs",
    }
    assert expected_tables.issubset(set(ddl["tables"]))

    assert normalize_database_url("postgres://u:p@db.example.com:5432/aivora") == (
        "postgresql+psycopg://u:p@db.example.com:5432/aivora"
    )
    assert normalize_database_url("postgresql://u:p@db.example.com:5432/aivora?sslmode=require") == (
        "postgresql+psycopg://u:p@db.example.com:5432/aivora?sslmode=require"
    )
    assert normalize_database_url("postgresql+psycopg2://u:p@localhost/aivora") == (
        "postgresql+psycopg://u:p@localhost/aivora"
    )

    masked = _sanitize_db_error("could not connect postgresql+psycopg://admin:SuperSecretPass@127.0.0.1:59999/db")
    assert "SuperSecretPass" not in masked
    assert "[REDACTED]" in masked

    bad_pg = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "production",
            "SECRET_KEY": "stage4-test-secret-key-32chars-minimum!",
            "DATABASE_URL": "postgresql://aivora_user:TopSecretDBPassword@127.0.0.1:59998/aivora?connect_timeout=1",
            "DATA_DIR": str(tmp_path / "pg_fail_data"),
            "UPLOAD_DIR": str(tmp_path / "pg_fail_uploads"),
            "GEMINI_API_KEY": "test-gemini-placeholder-unused",
        },
    )
    assert bad_pg["storage_backend"] == "postgresql"
    assert bad_pg["database_ready"] is False
    assert "TopSecretDBPassword" not in bad_pg["database_error"]

    # Restore clean SQLite test DB before exiting
    _setup_stage4_env(tmp_path)


def test_persistent_object_storage_survives_ephemeral_disk_wipe(tmp_path: Path, monkeypatch):
    _status, _data_dir, upload_dir = _setup_stage4_env(tmp_path)
    from app.database.session import SessionLocal
    import json
    import re
    import app.services.file_generation as fg_mod

    class FakePdfProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def chat_once(self, model, messages, images_base64=None):
            up = messages[-1]["content"]
            if '"chapters"' in up:
                m = re.search(r"(?:EXACTLY|Create)\s+(\d+)\s+(?:focused body )?chapter", up, re.I)
                n = int(m.group(1)) if m else 2
                return json.dumps(
                    {
                        "title": "Software Engineering Notes",
                        "subtitle": "Study Guide",
                        "executive_summary": "Overview of SDLC models.",
                        "chapters": [{"heading": f"Chapter {i+1}", "focus": "Core topic", "visual": "none"} for i in range(n)],
                    }
                )
            specs = json.loads(re.search(r"(\[\s*\{.*?\}\s*\])", up, re.S).group(1))
            return json.dumps(
                {
                    "expanded": [
                        {
                            "heading": s["heading"],
                            "subheading": "Iterative Delivery",
                            "paragraphs": ["Iterative delivery divides software construction into short increments."],
                            "bullets": ["Waterfall", "Agile Scrum"],
                            "table": None,
                            "diagram": None,
                            "code": None,
                            "key_takeaway": "Choose SDLC iteratively.",
                        }
                        for s in specs
                    ]
                }
            )

    monkeypatch.setattr(fg_mod, "get_active_provider", lambda _p="gemini": FakePdfProvider())

    with SessionLocal() as db:
        _, alice = register_account(
            db,
            username="alice_s4",
            email="alice_s4@example.com",
            full_name="Alice Stage4",
            password="StrongPassword!1",
        )
        _, bob = register_account(
            db,
            username="bob_s4",
            email="bob_s4@example.com",
            full_name="Bob Stage4",
            password="StrongPassword!2",
        )
        alice_id = alice["id"]
        bob_id = bob["id"]

        doc = upload_user_document(
            db,
            alice_id,
            "notes.txt",
            b"Software requirements engineering defines functional and non-functional specifications.",
        )
        buf = io.BytesIO()
        Image.new("RGB", (24, 24), color=(15, 110, 220)).save(buf, format="PNG")
        img_bytes = buf.getvalue()
        img = save_uploaded_image(db, alice_id, "blue_box.png", img_bytes)

        conv = create_conversation(db, alice_id, "PDF Revision Persistence")
        conv, user_msg, _ = prepare_turn_messages(
            db,
            user_id=alice_id,
            conversation_id=conv["id"],
            prompt="Create a 2-page PDF on Software Engineering",
        )
        pdf1 = execute_document_turn(
            db,
            user_id=alice_id,
            conversation_id=conv.id,
            user_message_id=user_msg.id,
            doc_intent={"is_document_request": True, "format": "pdf", "topic": "Software Engineering", "count": 2},
        )
        assert pdf1["ok"] is True
        file1_id = pdf1["file"]["file_id"]

        blob_count = db.query(StoredObjectBlob).filter(StoredObjectBlob.user_id == alice_id).count()
        assert blob_count == 3

        # Simulate Streamlit Cloud ephemeral disk wipe
        shutil.rmtree(upload_dir)
        upload_dir.mkdir(parents=True, exist_ok=True)
        assert not any(upload_dir.rglob("*"))

        restored_doc = get_user_document_bytes(db, alice_id, doc["id"])
        assert restored_doc is not None
        assert b"functional and non-functional" in restored_doc[0]

        restored_img = get_user_image_bytes(db, alice_id, img["id"])
        assert restored_img is not None
        assert restored_img[0] == img_bytes

        restored_pdf1 = get_user_generated_file_bytes(db, alice_id, file1_id)
        assert restored_pdf1 is not None
        assert restored_pdf1[0].startswith(b"%PDF")

        # Wipe disk again and verify follow-up revision rehydrates parent file automatically
        shutil.rmtree(upload_dir)
        upload_dir.mkdir(parents=True, exist_ok=True)
        conv, user_msg2, _ = prepare_turn_messages(
            db,
            user_id=alice_id,
            conversation_id=conv.id,
            prompt="Add more detail to the PDF",
        )
        pdf2 = execute_document_turn(
            db,
            user_id=alice_id,
            conversation_id=conv.id,
            user_message_id=user_msg2.id,
            doc_intent={
                "is_document_request": True,
                "format": "pdf",
                "topic": "Software Engineering",
                "count": 3,
                "previous_file_id": file1_id,
                "follow_up_instructions": "Add more detail",
            },
        )
        assert pdf2["ok"] is True
        assert pdf2["file"]["file_id"] != file1_id

        # Strict cross-user isolation
        assert get_user_document_bytes(db, bob_id, doc["id"]) is None
        assert get_user_image_bytes(db, bob_id, img["id"]) is None
        assert get_user_generated_file_bytes(db, bob_id, file1_id) is None
        assert load_persistent_object(db, user_id=bob_id, resource_type="document", resource_id=doc["id"]) is None

        # Deleting Alice purges persistent object blobs too
        delete_account(db, alice_id, password="StrongPassword!1")
        assert db.query(StoredObjectBlob).filter(StoredObjectBlob.user_id == alice_id).count() == 0


def test_supabase_storage_rest_adapter_and_fallback(tmp_path: Path, monkeypatch):
    _setup_stage4_env(tmp_path)
    from app.database.session import SessionLocal
    import services.object_storage as obj_mod

    monkeypatch.setenv("SUPABASE_URL", "https://demo-proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb-service-role-test-token")
    monkeypatch.setenv("SUPABASE_STORAGE_BUCKET", "aivora-bucket")
    assert get_object_storage_mode() == "supabase_storage+db"

    remote_store: dict[str, bytes] = {}
    calls: list[tuple[str, str]] = []

    class FakeResp:
        def __init__(self, status_code: int, content: bytes = b""):
            self.status_code = status_code
            self.content = content

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, content=b""):
            calls.append(("POST", url))
            assert headers and headers["Authorization"] == "Bearer sb-service-role-test-token"
            remote_store[url] = content
            return FakeResp(200)

        def get(self, url, headers=None):
            calls.append(("GET", url))
            data = remote_store.get(url)
            return FakeResp(200, data) if data is not None else FakeResp(404)

        def delete(self, url, headers=None):
            calls.append(("DELETE", url))
            remote_store.pop(url, None)
            return FakeResp(200)

    monkeypatch.setattr(obj_mod.httpx, "Client", FakeClient)

    with SessionLocal() as db:
        _, user = register_account(
            db,
            username="sb_user",
            email="sb_user@example.com",
            full_name="Supabase Test",
            password="StrongPassword!3",
        )
        user_id = user["id"]
        blob = save_persistent_object(
            db,
            user_id=user_id,
            resource_type="document",
            resource_id=99,
            filename="cloud.txt",
            mime_type="text/plain",
            raw_bytes=b"hello supabase",
        )
        assert blob.object_key == f"user_{user_id}/document/99_cloud.txt"
        assert blob.data is None  # Stored remotely in Supabase rather than duplicating in DB

        loaded = load_persistent_object(db, user_id=user_id, resource_type="document", resource_id=99)
        assert loaded == b"hello supabase"

        obj_mod.delete_persistent_object(db, user_id=user_id, resource_type="document", resource_id=99)
        assert len(remote_store) == 0
        assert [c[0] for c in calls] == ["POST", "GET", "DELETE"]


def test_streamlit_apptest_renders_stage4_cleanly(tmp_path: Path):
    from streamlit.testing.v1 import AppTest

    _setup_stage4_env(tmp_path)
    at = AppTest.from_file(str(APP_DIR / "app.py"), default_timeout=15)
    at.run()
    assert not at.exception
    assert any("AIVORA" in getattr(m, "value", "") for m in at.markdown)
