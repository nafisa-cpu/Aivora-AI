"""Stage 2 tests: auth, session isolation, conversations, Gemini streaming, edit/regen/retry, memory, settings, AppTest."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

APP_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = APP_DIR.parent / "backend"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(BACKEND_DIR) in sys.path:
    sys.path.remove(str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR))

from core.bootstrap import bootstrap_runtime
from core.session_auth import (
    AuthServiceError,
    delete_account,
    login_account,
    provision_guest_session,
    register_account,
    resolve_user_from_token,
    revoke_session_token,
    update_profile,
)
from services.chat_service import ChatOwnershipError, prepare_turn_messages, stream_gemini_reply
from services.store import (
    add_memory,
    clear_all_conversations,
    create_conversation,
    delete_conversation,
    delete_memory,
    delete_message,
    get_conversation_with_messages,
    get_or_create_settings,
    list_conversations,
    list_memories,
    update_conversation,
    update_memory,
    update_settings,
)


def _setup_isolated_db(tmp_path):
    data_dir = tmp_path / "data"
    upload_dir = tmp_path / "uploads"
    db_file = data_dir / "stage2_test.db"
    status = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "development",
            "SECRET_KEY": "stage2_test_secret_key_at_least_32_characters",
            "GEMINI_API_KEY": "AIzaSyStage2MockKeyNeverReal12345678",
            "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "DATA_DIR": str(data_dir),
            "UPLOAD_DIR": str(upload_dir),
        },
    )
    assert status["database_ready"] is True
    return data_dir, upload_dir


def test_auth_guest_register_login_revocation_and_delete(tmp_path):
    _data_dir, upload_dir = _setup_isolated_db(tmp_path)
    from app.database.session import SessionLocal

    with SessionLocal() as db:
        g_tok, g_user = provision_guest_session(db)
        assert g_user["is_guest"] is True
        assert resolve_user_from_token(db, g_tok).id == g_user["id"]

        assert revoke_session_token(db, g_tok) is True
        assert resolve_user_from_token(db, g_tok) is None

        tok_a, user_a = register_account(
            db,
            username="alice_st",
            email="Alice@Example.com",
            full_name="Alice S",
            password="Password123!",
        )
        assert user_a["is_guest"] is False
        assert user_a["email"] == "alice@example.com"

        with pytest.raises(AuthServiceError):
            register_account(db, username="alice_st", email="other@example.com", full_name="Dup", password="Password123!")

        with pytest.raises(AuthServiceError):
            login_account(db, identifier="alice_st", password="WrongPassword")

        tok_login, user_login = login_account(db, identifier="alice@example.com", password="Password123!")
        assert user_login["id"] == user_a["id"]
        assert resolve_user_from_token(db, tok_login).id == user_a["id"]

        updated = update_profile(db, user_a["id"], "Alice Updated")
        assert updated["full_name"] == "Alice Updated"

        # Upload dir cleanup + password check on delete
        u_dir = upload_dir / f"user_{user_a['id']}"
        u_dir.mkdir(parents=True, exist_ok=True)
        (u_dir / "note.txt").write_text("private", encoding="utf-8")

        with pytest.raises(AuthServiceError):
            delete_account(db, user_a["id"], password="BadPassword")

        delete_account(db, user_a["id"], password="Password123!")
        assert not u_dir.exists()
        assert resolve_user_from_token(db, tok_a) is None


def test_conversations_memories_settings_and_cross_user_isolation(tmp_path):
    _setup_isolated_db(tmp_path)
    from app.database.session import SessionLocal

    with SessionLocal() as db:
        _, ua = register_account(db, username="user_a", email="a@test.com", full_name="A", password="Password123!")
        _, ub = register_account(db, username="user_b", email="b@test.com", full_name="B", password="Password123!")

        c1 = create_conversation(db, ua["id"], "Python Notes")
        c2 = create_conversation(db, ua["id"], "Saved Architecture")
        update_conversation(db, ua["id"], c2["id"], is_saved=True, title="Saved System Design")

        # User A search & saved filters
        assert list_conversations(db, ua["id"], search="Python")["total"] == 1
        saved = list_conversations(db, ua["id"], saved_only=True)
        assert saved["total"] == 1 and saved["items"][0]["title"] == "Saved System Design"

        # Cross-user isolation on conversations
        assert list_conversations(db, ub["id"])["total"] == 0
        assert get_conversation_with_messages(db, ub["id"], c1["id"]) is None
        assert update_conversation(db, ub["id"], c1["id"], title="Hacked") is None
        assert delete_conversation(db, ub["id"], c1["id"]) is False

        # Memories CRUD + PII guard + isolation
        mem = add_memory(db, ua["id"], category="preference", content="Prefer concise Python examples")
        assert len(list_memories(db, ua["id"])) == 1
        assert len(list_memories(db, ub["id"])) == 0
        assert update_memory(db, ub["id"], mem["id"], content="Tampered") is None
        assert delete_memory(db, ub["id"], mem["id"]) is False

        with pytest.raises(ValueError):
            add_memory(db, ua["id"], category="fact", content="api_key=real_secret_value_12345", source="auto")

        upd_mem = update_memory(db, ua["id"], mem["id"], category="instruction", content="Use Python 3.11 syntax")
        assert upd_mem["category"] == "instruction"
        assert delete_memory(db, ua["id"], mem["id"]) is True

        # Settings persistence
        s_a = update_settings(db, ua["id"], theme="light", language="hi", response_style="detailed", voice_rate=1.4)
        assert s_a["theme"] == "light" and s_a["language"] == "hi" and s_a["voice_rate"] == 1.4
        assert get_or_create_settings(db, ub["id"])["theme"] == "dark"

        # Clear all conversations only deletes User A's
        create_conversation(db, ub["id"], "User B Private Chat")
        clear_all_conversations(db, ua["id"])
        assert list_conversations(db, ua["id"])["total"] == 0
        assert list_conversations(db, ub["id"])["total"] == 1


def test_gemini_streaming_edit_regenerate_delete_retry_and_isolation(tmp_path, monkeypatch):
    _setup_isolated_db(tmp_path)
    from app.ai.base_provider import ProviderError
    from app.database.session import SessionLocal
    import services.chat_service as chat_svc

    captured_calls = []

    class FakeGeminiProvider:
        def __init__(self):
            self.fail_next = False
            self.last_used_model = "gemini-3.1-flash-lite"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            captured_calls.append({"model": model, "messages": list(messages)})
            if self.fail_next:
                self.fail_next = False
                raise ProviderError("HTTP 503 temporary overload on Gemini")
            if isinstance(metadata_out, dict):
                metadata_out["actual_model"] = model
                metadata_out["fallback_used"] = False
            last_user = messages[-1]["content"]
            for tok in ("Reply: ", last_user.upper()):
                yield tok

    fake_provider = FakeGeminiProvider()
    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": fake_provider)

    with SessionLocal() as db:
        _, ua = register_account(db, username="chat_a", email="ca@test.com", full_name="CA", password="Password123!")
        _, ub = register_account(db, username="chat_b", email="cb@test.com", full_name="CB", password="Password123!")

        add_memory(db, ua["id"], category="preference", content="Keep answers structured")

        # 1. Initial streamed turn
        conv, u1, eff1 = prepare_turn_messages(db, user_id=ua["id"], conversation_id=None, prompt="hello world")
        res1 = {}
        out1 = "".join(
            stream_gemini_reply(
                db,
                user_id=ua["id"],
                conversation_id=conv.id,
                user_message_id=u1.id,
                prompt=eff1,
                model_name="gemini-3.1-flash-lite",
                result_out=res1,
            )
        )
        assert out1 == "Reply: HELLO WORLD"
        assert res1["ok"] is True
        assert "Keep answers structured" in captured_calls[-1]["messages"][0]["content"]

        # Cross-user cannot chat into or delete User A's conversation/messages
        with pytest.raises(ChatOwnershipError):
            prepare_turn_messages(db, user_id=ub["id"], conversation_id=conv.id, prompt="hijack")
        assert delete_message(db, ub["id"], conv.id, u1.id) is False

        # 2. Failed turn + Retry recovery without duplicating user message
        fake_provider.fail_next = True
        _, u2, eff2 = prepare_turn_messages(db, user_id=ua["id"], conversation_id=conv.id, prompt="explain trees")
        res_fail = {}
        fail_out = "".join(
            stream_gemini_reply(
                db,
                user_id=ua["id"],
                conversation_id=conv.id,
                user_message_id=u2.id,
                prompt=eff2,
                result_out=res_fail,
            )
        )
        assert res_fail["ok"] is False
        assert "HTTP 503" in fail_out

        # Retry reuses u2 and deletes failed assistant bubble cleanly
        _, u2_retry, eff2_retry = prepare_turn_messages(
            db,
            user_id=ua["id"],
            conversation_id=conv.id,
            prompt="",
            retry_failed_message_id=res_fail["error_message_id"],
        )
        assert u2_retry.id == u2.id
        res_retry = {}
        ok_retry = "".join(
            stream_gemini_reply(
                db,
                user_id=ua["id"],
                conversation_id=conv.id,
                user_message_id=u2_retry.id,
                prompt=eff2_retry,
                result_out=res_retry,
            )
        )
        assert res_retry["ok"] is True and ok_retry == "Reply: EXPLAIN TREES"

        # Ensure u2 was never duplicated
        msgs_now = get_conversation_with_messages(db, ua["id"], conv.id)["messages"]
        assert [m["content"] for m in msgs_now if m["role"] == "user"] == ["hello world", "explain trees"]

        # 3. Regenerate last assistant reply
        last_asst_id = msgs_now[-1]["id"]
        _, u_reg, eff_reg = prepare_turn_messages(
            db,
            user_id=ua["id"],
            conversation_id=conv.id,
            prompt="",
            regenerate_from_message_id=last_asst_id,
        )
        assert u_reg.id == u2.id
        res_reg = {}
        "".join(
            stream_gemini_reply(
                db,
                user_id=ua["id"],
                conversation_id=conv.id,
                user_message_id=u_reg.id,
                prompt=eff_reg,
                result_out=res_reg,
            )
        )
        assert res_reg["ok"] is True

        # 4. Edit first user message -> deletes downstream messages & regenerates
        _, u_edit, eff_edit = prepare_turn_messages(
            db,
            user_id=ua["id"],
            conversation_id=conv.id,
            prompt="edited question",
            edit_message_id=u1.id,
        )
        "".join(
            stream_gemini_reply(
                db,
                user_id=ua["id"],
                conversation_id=conv.id,
                user_message_id=u_edit.id,
                prompt=eff_edit,
            )
        )
        final_msgs = get_conversation_with_messages(db, ua["id"], conv.id)["messages"]
        assert len(final_msgs) == 2
        assert final_msgs[0]["content"] == "edited question"
        assert final_msgs[1]["content"] == "Reply: EDITED QUESTION"


def test_stage2_streamlit_apptest_end_to_end(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    import app.ai.gemini_provider as gemini_mod

    data_dir = tmp_path / "at_data"
    upload_dir = tmp_path / "at_uploads"
    db_file = data_dir / "stage2_apptest.db"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("SECRET_KEY", "apptest_secret_key_minimum_32_characters_ok")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyStage2AppTestFakeKey12345678")

    async def fake_check(self, model_name, force_refresh=False):
        return {
            "provider": "gemini",
            "state": "connected",
            "status_color": "green",
            "gemini_available": True,
            "configured_model": model_name,
            "message": f"Google Gemini API connected ({model_name}).",
            "installed_models": [model_name, "gemini-3.5-flash-lite"],
        }

    async def fake_stream(self, model, messages, images_base64=None, metadata_out=None, timeout_seconds=None):
        if isinstance(metadata_out, dict):
            metadata_out["actual_model"] = model
            metadata_out["fallback_used"] = False
        prompt = messages[-1]["content"]
        yield f"Streamed answer for: {prompt}"

    monkeypatch.setattr(gemini_mod.GeminiProvider, "check_connection", fake_check)
    monkeypatch.setattr(gemini_mod.GeminiProvider, "stream_chat", fake_stream)

    at = AppTest.from_file(str(APP_DIR / "app.py"), default_timeout=20)
    at.run()
    assert not at.exception
    assert any("Gemini Ready" in s.value for s in at.sidebar.success)

    # 1. Send a chat message via st.chat_input
    at.chat_input[0].set_value("What is binary search?").run()
    assert not at.exception
    all_md = "\n".join(m.value for m in at.markdown)
    assert "What is binary search?" in all_md
    assert "Streamed answer for: What is binary search?" in all_md

    # 2. Switch to Memory view and save a memory
    at.sidebar.button(key="nav_tab_memory").click().run()
    assert not at.exception
    at.text_input[1].set_value("Always include time complexity").run()
    at.button(key="FormSubmitter:add_memory_form-Save Memory").click().run()
    assert not at.exception
    assert any(ti.value == "Always include time complexity" for ti in at.text_input)

    # 3. Switch to Settings view and switch theme to light
    at.sidebar.button(key="nav_tab_settings").click().run()
    assert not at.exception
    at.selectbox[1].set_value("light").run()
    at.button(key="FormSubmitter:settings_form-Save Settings").click().run()
    assert not at.exception
    assert any("Settings saved." in s.value for s in at.success)

    # 4. Retry Gemini connection button works cleanly
    at.sidebar.button(key="sidebar_retry_gemini").click().run()
    assert not at.exception
    assert any("Gemini Ready" in s.value for s in at.sidebar.success)
