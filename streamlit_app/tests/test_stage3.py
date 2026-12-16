"""Stage 3 tests: Documents/RAG, Web Research, Mermaid, Vision, FLUX Gen/Edit, Voice, PDF/PPTX revisions, Sandbox."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import re
import sys

import docx
import httpx
from PIL import Image
from pptx import Presentation
import pymupdf
import pytest

APP_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = APP_DIR.parent / "backend"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(BACKEND_DIR) in sys.path:
    sys.path.remove(str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR))

from core.bootstrap import bootstrap_runtime
from core.session_auth import register_account
from services.chat_service import (
    classify_turn_route,
    execute_document_turn,
    execute_image_turn,
    prepare_turn_messages,
    stream_gemini_reply,
)
from services.multimodal_service import (
    analyze_user_document,
    compare_user_documents,
    delete_user_document,
    get_user_generated_file_bytes,
    get_user_image_bytes,
    list_user_documents,
    render_pdf_preview_pngs,
    save_uploaded_image,
    transcribe_voice_bytes,
    upload_user_document,
)
from ui.mermaid_component import split_markdown_and_mermaid


def _setup_stage3_env(tmp_path):
    data_dir = tmp_path / "data"
    upload_dir = tmp_path / "uploads"
    db_file = data_dir / "stage3_test.db"
    status = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "development",
            "SECRET_KEY": "stage3_test_secret_key_min_32_characters_ok",
            "GEMINI_API_KEY": "AIzaSyStage3MockKeyNeverReal12345678",
            "CLOUDFLARE_ACCOUNT_ID": "cf_acct_stage3_test",
            "CLOUDFLARE_API_TOKEN": "cf_tok_stage3_secret",
            "CLOUDFLARE_IMAGE_MODEL": "@cf/black-forest-labs/flux-1-schnell",
            "CLOUDFLARE_IMAGE_EDIT_MODEL": "@cf/black-forest-labs/flux-2-klein-4b",
            "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "DATA_DIR": str(data_dir),
            "UPLOAD_DIR": str(upload_dir),
        },
    )
    assert status["database_ready"] is True
    return data_dir, upload_dir


def _make_sample_pdf_bytes(text_p1: str, text_p2: str) -> bytes:
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), text_p1)
    p2 = doc.new_page()
    p2.insert_text((72, 72), text_p2)
    return doc.tobytes()


def _make_sample_docx_bytes(text: str) -> bytes:
    d = docx.Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _make_sample_pptx_bytes(title: str, body: str) -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = title
    slide.placeholders[1].text = body
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_documents_upload_rag_citations_analysis_and_isolation(tmp_path, monkeypatch):
    _setup_stage3_env(tmp_path)
    from app.database.session import SessionLocal
    import services.chat_service as chat_svc
    import services.multimodal_service as mm_svc

    pdf_bytes = _make_sample_pdf_bytes(
        "SEPM Unit 1: COCOMO calculates software effort using KLOC and mode exponents.",
        "SEPM Unit 2: Spiral model integrates iterative prototyping with systematic risk analysis.",
    )
    docx_bytes = _make_sample_docx_bytes("Agile Scrum uses sprint backlogs and daily standups.")
    pptx_bytes = _make_sample_pptx_bytes("DevOps Pipeline", "Automated CI/CD testing and deployment.")
    txt_bytes = b"Waterfall requires formal phase sign-off before next stage."

    class RagFakeProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def chat_once(self, model, messages, images_base64=None):
            return f"Analyzed from context: {messages[-1]['content'][:60]}"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            sys_txt = messages[0]["content"]
            assert "COCOMO" in sys_txt
            if isinstance(metadata_out, dict):
                metadata_out["actual_model"] = model
            yield "COCOMO estimates effort using KLOC (Page 1)."

    monkeypatch.setattr(mm_svc, "get_active_provider", lambda _p="gemini": RagFakeProvider())
    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": RagFakeProvider())

    with SessionLocal() as db:
        _, ua = register_account(db, username="doc_a", email="da@test.com", full_name="DA", password="Password123!")
        _, ub = register_account(db, username="doc_b", email="db@test.com", full_name="DB", password="Password123!")

        d_pdf = upload_user_document(db, ua["id"], "sepm.pdf", pdf_bytes)
        d_docx = upload_user_document(db, ua["id"], "agile.docx", docx_bytes)
        d_pptx = upload_user_document(db, ua["id"], "devops.pptx", pptx_bytes)
        d_txt = upload_user_document(db, ua["id"], "waterfall.txt", txt_bytes)

        assert d_pdf["page_count"] == 2 and d_pdf["chunk_count"] >= 2
        assert d_pptx["page_count"] == 1
        assert len(list_user_documents(db, ua["id"])) == 4
        assert len(list_user_documents(db, ub["id"])) == 0

        # Cross-user document analysis/delete denied
        with pytest.raises(ValueError):
            analyze_user_document(db, user_id=ub["id"], document_id=d_pdf["id"], mode="summarize")
        assert delete_user_document(db, ub["id"], d_pdf["id"]) is False

        # Summarize / Key Points / Explain Paragraph / Compare
        s_res = analyze_user_document(db, user_id=ua["id"], document_id=d_pdf["id"], mode="summarize")
        assert s_res["citations"] and s_res["citations"][0]["filename"] == "sepm.pdf"
        c_res = compare_user_documents(db, user_id=ua["id"], document_ids=[d_pdf["id"], d_docx["id"]])
        assert len(c_res["citations"]) >= 2

        # Chat RAG streaming produces page citations
        conv, umsg, eff = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=None, prompt="Explain COCOMO from the PDF"
        )
        out_meta = {}
        reply = "".join(
            stream_gemini_reply(
                db,
                user_id=ua["id"],
                conversation_id=conv.id,
                user_message_id=umsg.id,
                prompt=eff,
                document_ids=[d_pdf["id"]],
                result_out=out_meta,
            )
        )
        assert "COCOMO" in reply
        assert out_meta["citations"] and out_meta["citations"][0]["page_number"] == 1

        # Clean up one doc
        assert delete_user_document(db, ua["id"], d_txt["id"]) is True
        assert delete_user_document(db, ua["id"], d_pptx["id"]) is True


def test_web_research_mermaid_and_python_sandbox(tmp_path, monkeypatch):
    _setup_stage3_env(tmp_path)
    from app.database.session import SessionLocal
    from app.security.code_sandbox import run_python_sandboxed
    import services.chat_service as chat_svc

    captured_sys = []

    async def fake_web_search(query, max_results=3):
        return {
            "available": True,
            "results": [
                {"title": "Python Docs", "url": "https://docs.python.org/3/", "snippet": "Official Python docs."}
            ],
            "reason": "",
        }

    class MermaidWebFakeProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            captured_sys.append(messages[0]["content"])
            if isinstance(metadata_out, dict):
                metadata_out["actual_model"] = model
            yield "Here is the flowchart:\n```mermaid\nflowchart TD\n    A([Start]) --> B([End])\n```\nDone."

    monkeypatch.setattr(chat_svc, "run_web_research", fake_web_search)
    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": MermaidWebFakeProvider())

    with SessionLocal() as db:
        _, u = register_account(db, username="web_u", email="wu@test.com", full_name="WU", password="Password123!")
        conv, umsg, eff = prepare_turn_messages(
            db, user_id=u["id"], conversation_id=None, prompt="Create a flowchart for Python auth"
        )
        out_meta = {}
        full = "".join(
            stream_gemini_reply(
                db,
                user_id=u["id"],
                conversation_id=conv.id,
                user_message_id=umsg.id,
                prompt=eff,
                use_web_research=True,
                result_out=out_meta,
            )
        )
        assert "VISUAL FLOWCHART REQUIREMENT" in captured_sys[-1]
        assert out_meta["web_sources"][0]["url"] == "https://docs.python.org/3/"
        segs = split_markdown_and_mermaid(full)
        assert [s[0] for s in segs] == ["markdown", "mermaid", "markdown"]
        assert "flowchart TD" in segs[1][1]

    # Python safe sandbox verification
    ok_res = run_python_sandboxed("print(sum([10, 20, 12]))")
    assert ok_res["ok"] is True and ok_res["stdout"].strip() == "42"
    blocked = run_python_sandboxed("import os\nprint(os.getcwd())")
    assert blocked["ok"] is False and "blocked" in blocked["stderr"].lower()


def test_vision_cloudflare_image_gen_edit_and_isolation(tmp_path, monkeypatch):
    _setup_stage3_env(tmp_path)
    from app.database.session import SessionLocal
    import app.services.image_generation as img_gen_mod
    import services.chat_service as chat_svc

    buf_small = io.BytesIO()
    Image.new("RGB", (64, 64), color=(10, 180, 220)).save(buf_small, format="JPEG")
    jpg_b64 = base64.b64encode(buf_small.getvalue()).decode("ascii")

    buf_big = io.BytesIO()
    Image.new("RGB", (900, 700), color=(250, 120, 40)).save(buf_big, format="PNG")
    big_png = buf_big.getvalue()

    cf_calls = []

    class FakeCfClient:
        async def post(self, url, headers=None, json=None, data=None, files=None):
            cf_calls.append({"url": url, "json": json, "data": data, "has_files": bool(files)})
            if files:
                _fname, fbytes, _mime = files["input_image_0"]
                with Image.open(io.BytesIO(fbytes)) as im:
                    assert max(im.size) <= 504
            return httpx.Response(
                200,
                json={"success": True, "errors": [], "messages": [], "result": {"image": jpg_b64}},
                headers={"content-type": "application/json"},
            )

    monkeypatch.setattr(img_gen_mod, "_get_cf_http_client", lambda _t: FakeCfClient())

    seen_vision = []

    class VisionFakeProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            seen_vision.append(images_base64)
            yield "I see an orange rectangle in the uploaded image."

    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": VisionFakeProvider())

    with SessionLocal() as db:
        _, ua = register_account(db, username="img_a", email="ia@test.com", full_name="IA", password="Password123!")
        _, ub = register_account(db, username="img_b", email="ib@test.com", full_name="IB", password="Password123!")

        # 1. Image generation routing + Cloudflare FLUX Schnell
        conv, u1, eff1 = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=None, prompt="Generate an image of a futuristic city"
        )
        route1 = classify_turn_route(db, user_id=ua["id"], conversation_id=conv.id, prompt=eff1)
        assert route1["route"] == "image_gen"
        gen_res = execute_image_turn(
            db, user_id=ua["id"], conversation_id=conv.id, user_message_id=u1.id, prompt=eff1, mode="image_gen"
        )
        assert gen_res["ok"] is True
        gen_id = gen_res["image"]["image_id"]
        assert "flux-1-schnell" in cf_calls[-1]["url"]
        assert get_user_image_bytes(db, ua["id"], gen_id) is not None
        assert get_user_image_bytes(db, ub["id"], gen_id) is None

        # 2. Upload image -> Gemini Vision Q&A (does NOT route to edit/gen)
        up = save_uploaded_image(db, ua["id"], "photo.png", big_png)
        route_vis = classify_turn_route(
            db, user_id=ua["id"], conversation_id=conv.id, prompt="What colour is in this photo?", has_attached_image=True
        )
        assert route_vis["route"] == "chat"
        _, u2, eff2 = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=conv.id, prompt="What colour is in this photo?", uploaded_image_id=up["id"]
        )
        vis_reply = "".join(
            stream_gemini_reply(
                db, user_id=ua["id"], conversation_id=conv.id, user_message_id=u2.id, prompt=eff2, attached_image_id=up["id"]
            )
        )
        assert "orange" in vis_reply.lower()
        assert seen_vision[0] and len(seen_vision[0][0]) > 20

        # 3. Image edit request -> Cloudflare FLUX.2 Klein 4B multipart edit
        route_edit = classify_turn_route(
            db,
            user_id=ua["id"],
            conversation_id=conv.id,
            prompt="Put a baby cat next to this cat",
            has_attached_image=True,
        )
        assert route_edit["route"] == "image_edit"
        _, u3, eff3 = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=conv.id, prompt="Put a baby cat next to this cat", uploaded_image_id=up["id"]
        )
        edit_res = execute_image_turn(
            db,
            user_id=ua["id"],
            conversation_id=conv.id,
            user_message_id=u3.id,
            prompt=eff3,
            mode="image_edit",
            source_image_id=up["id"],
        )
        assert edit_res["ok"] is True
        assert "flux-2-klein-4b" in cf_calls[-1]["url"]
        assert cf_calls[-1]["has_files"] is True
        assert edit_res["image"]["image_id"] != up["id"]


def test_voice_stt_and_pdf_pptx_revisions_with_isolation(tmp_path, monkeypatch):
    _setup_stage3_env(tmp_path)
    from app.database.session import SessionLocal
    import app.services.file_generation as fg_mod
    import services.multimodal_service as mm_svc

    class FakeVoiceAndFileProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def transcribe_audio(self, audio_bytes, mime_type, language="auto", filename="", model=None):
            return {"transcript": "Hello AIVORA, create a 5-page PDF on Python.", "model": self.last_used_model}

        async def chat_once(self, model, messages, images_base64=None, timeout_seconds=None):
            up = messages[-1]["content"]
            if '"content_slides"' in up:
                m = re.search(r"EXACTLY\s+(\d+)\s+core content slide", up, re.I)
                n = int(m.group(1)) if m else 2
                return json.dumps(
                    {
                        "title": "Python Guide",
                        "subtitle": "Slides",
                        "agenda_items": ["Basics", "Architecture", "Examples"],
                        "content_slides": [
                            {
                                "title": f"Slide {i+1}",
                                "layout": "split",
                                "bullets": ["Point A", "Point B", "Point C"],
                                "callout": "Key highlight",
                                "speaker_notes": "Presenter note.",
                            }
                            for i in range(n)
                        ],
                        "conclusion": {
                            "title": "Conclusion",
                            "takeaways": ["Takeaway 1", "Takeaway 2"],
                            "closing_note": "Wrap up.",
                        },
                        "references": ["Python Docs"],
                    }
                )
            if '"chapters"' in up:
                m = re.search(r"(?:EXACTLY|Create)\s+(\d+)\s+(?:focused body )?chapter", up, re.I)
                n = int(m.group(1)) if m else 4
                return json.dumps(
                    {
                        "title": "Python Notes",
                        "subtitle": "Study Guide",
                        "executive_summary": "Overview of Python programming.",
                        "chapters": [{"heading": f"Chapter {i+1}", "focus": "Core topic", "visual": "none"} for i in range(n)],
                    }
                )
            specs = json.loads(re.search(r"(\[\s*\{.*?\}\s*\])", up, re.S).group(1))
            return json.dumps(
                {
                    "expanded": [
                        {
                            "heading": s["heading"],
                            "subheading": "Concept & Example",
                            "paragraphs": ["Detailed explanation paragraph 1.", "Real-world example paragraph 2."],
                            "bullets": ["Point 1", "Point 2"],
                            "table": None,
                            "diagram": None,
                            "code": "print('hello')",
                            "key_takeaway": "Key takeaway.",
                        }
                        for s in specs
                    ]
                }
            )

    provider = FakeVoiceAndFileProvider()
    monkeypatch.setattr(mm_svc, "get_active_provider", lambda _p="gemini": provider)
    monkeypatch.setattr(fg_mod, "get_active_provider", lambda _p="gemini": provider)

    # 1. Voice STT test
    stt = transcribe_voice_bytes(audio_bytes=b"RIFF_WAV_DATA" * 10, mime_type="audio/wav", language="en")
    assert stt["transcript"] == "Hello AIVORA, create a 5-page PDF on Python."

    with SessionLocal() as db:
        _, ua = register_account(db, username="pdf_a", email="pa@test.com", full_name="PA", password="Password123!")
        _, ub = register_account(db, username="pdf_b", email="pb@test.com", full_name="PB", password="Password123!")

        # 2. Create 5-page PDF
        conv, u1, eff1 = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=None, prompt="Create a 5-page PDF on Python."
        )
        r1 = classify_turn_route(db, user_id=ua["id"], conversation_id=conv.id, prompt=eff1)
        assert r1["route"] == "document" and r1["doc_intent"]["format"] == "pdf"
        d1 = execute_document_turn(
            db, user_id=ua["id"], conversation_id=conv.id, user_message_id=u1.id, doc_intent=r1["doc_intent"]
        )
        assert d1["ok"] is True and d1["file"]["page_count"] == 5
        f1_bytes, _, _ = get_user_generated_file_bytes(db, ua["id"], d1["file"]["file_id"])
        assert len(render_pdf_preview_pngs(f1_bytes, max_pages=2)) == 2
        assert get_user_generated_file_bytes(db, ub["id"], d1["file"]["file_id"]) is None

        # 3. Revision follow-up chains cleanly onto d1 without losing conversation context
        _, u2, eff2 = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=conv.id, prompt="Increase the PDF to 7 pages."
        )
        r2 = classify_turn_route(db, user_id=ua["id"], conversation_id=conv.id, prompt=eff2)
        assert r2["route"] == "document" and r2["doc_intent"]["is_revision"] is True
        assert r2["doc_intent"]["previous_file_id"] == d1["file"]["file_id"]
        d2 = execute_document_turn(
            db, user_id=ua["id"], conversation_id=conv.id, user_message_id=u2.id, doc_intent=r2["doc_intent"]
        )
        assert d2["ok"] is True
        assert d2["file"]["parent_file_id"] == d1["file"]["file_id"]
        assert d2["file"]["page_count"] == 7

        # 4. Separate PPTX generation (5 slides)
        conv_p, up1, eff_p = prepare_turn_messages(
            db, user_id=ua["id"], conversation_id=None, prompt="Create a 5-slide PPT on Python."
        )
        rp = classify_turn_route(db, user_id=ua["id"], conversation_id=conv_p.id, prompt=eff_p)
        assert rp["route"] == "document" and rp["doc_intent"]["format"] == "pptx"
        dp = execute_document_turn(
            db, user_id=ua["id"], conversation_id=conv_p.id, user_message_id=up1.id, doc_intent=rp["doc_intent"]
        )
        assert dp["ok"] is True and dp["file"]["slide_count"] == 5


def test_stage3_streamlit_apptest_panels_and_toggles(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    import app.ai.gemini_provider as gemini_mod

    data_dir = tmp_path / "st3_data"
    upload_dir = tmp_path / "st3_uploads"
    db_file = data_dir / "stage3_apptest.db"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("SECRET_KEY", "stage3_apptest_secret_key_min_32_chars")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyStage3AppTestFakeKey12345678")

    async def fake_check(self, model_name, force_refresh=False):
        return {
            "provider": "gemini",
            "state": "connected",
            "status_color": "green",
            "gemini_available": True,
            "configured_model": model_name,
            "message": f"Google Gemini API connected ({model_name}).",
            "installed_models": [model_name],
        }

    monkeypatch.setattr(gemini_mod.GeminiProvider, "check_connection", fake_check)

    at = AppTest.from_file(str(APP_DIR / "app.py"), default_timeout=20)
    at.run()
    assert not at.exception
    assert any(t.key == "chat_web_mode" for t in at.toggle)
    assert any(t.key == "chat_imggen_mode" for t in at.toggle)

    # Open Docs panel cleanly
    at.sidebar.button(key="nav_tab_docs").click().run()
    assert not at.exception
    assert any("Document Intelligence & RAG" in s.value for s in at.subheader)
