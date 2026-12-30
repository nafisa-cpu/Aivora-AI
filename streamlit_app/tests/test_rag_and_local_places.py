"""Regression tests for Task 1 (RAG vs PDF/PPTX routing) and Task 2 (real-time local places)."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import httpx
import pymupdf

APP_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = APP_DIR.parent / "backend"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(BACKEND_DIR) in sys.path:
    sys.path.remove(str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR))

from app.models.entities import GeneratedFile
from core.async_bridge import run_async
from core.bootstrap import bootstrap_runtime
from core.session_auth import register_account
import services.chat_service as chat_svc
from services.chat_service import (
    classify_turn_route,
    prepare_turn_messages,
    resolve_document_intent_safely,
    stream_gemini_reply,
)
import services.local_places as lp_mod
from services.local_places import (
    _extract_jsonld_places_from_html,
    build_local_places_system_prompt,
    parse_local_place_intent,
    search_live_local_places,
)
from services.multimodal_service import upload_user_document


def _setup_test_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    upload_dir = tmp_path / "uploads"
    db_file = data_dir / "rag_places.db"
    status = bootstrap_runtime(
        force_reload=True,
        secrets_override={
            "APP_ENV": "development",
            "SECRET_KEY": "rag-places-regression-secret-key-32chars!",
            "GEMINI_API_KEY": "AIzaSyRagPlacesMockNeverReal12345",
            "CLOUDFLARE_ACCOUNT_ID": "",
            "CLOUDFLARE_API_TOKEN": "",
            "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
            "DATA_DIR": str(data_dir),
            "UPLOAD_DIR": str(upload_dir),
            "WEB_SEARCH_PROVIDER": "duckduckgo",
            "EMBEDDING_AUTO_DOWNLOAD": "false",
        },
    )
    assert status["database_ready"] is True


def _make_two_page_pdf() -> bytes:
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Page One Alpha: COCOMO estimates software development effort using KLOC and Effort Adjustment Factors.")
    p2 = doc.new_page()
    p2.insert_text((72, 72), "Page Two Beta: Spiral model combines iterative prototyping with structured risk management cycles.")
    return doc.tobytes()


def test_task1_rag_questions_never_trigger_file_generation_and_respect_chat_only(tmp_path: Path, monkeypatch):
    _setup_test_env(tmp_path)
    from app.database.session import SessionLocal

    # Negative / chat-only overrides must ALWAYS block PDF/PPTX creation
    chat_only_prompts = [
        "Explain COCOMO. Do not generate a PDF.",
        "Give me 5-page notes on Python. Answer in chat only.",
        "Create a summary of the PDF. Don't create a PPTX or PDF.",
        "Explain risk analysis without creating a PDF file.",
        "List the topics in chat, no PDF needed.",
        "According to the uploaded PDF, give me a summary of page 2.",
        "Can you write the key points from this PDF?",
        "Make a list of differences between Page 1 and Page 2 from the uploaded document.",
        "Explain the slides in the uploaded presentation in detail.",
    ]
    for p in chat_only_prompts:
        assert resolve_document_intent_safely(p, has_selected_docs=True, previous_doc=None) is None, f"Should stay in chat: {p}"

    # Explicit PDF / PPTX creation requests MUST still resolve cleanly
    explicit_pdf = resolve_document_intent_safely("Create a 5-page PDF on Python.", has_selected_docs=False, previous_doc=None)
    assert explicit_pdf is not None and explicit_pdf["format"] == "pdf" and explicit_pdf["count"] == 5

    explicit_pptx = resolve_document_intent_safely("Create a 10-slide PPT on Machine Learning.", has_selected_docs=False, previous_doc=None)
    assert explicit_pptx is not None and explicit_pptx["format"] == "pptx" and explicit_pptx["count"] == 10

    convert_pdf = resolve_document_intent_safely("Convert these uploaded notes into a PDF study guide.", has_selected_docs=True, previous_doc=None)
    assert convert_pdf is not None and convert_pdf["format"] == "pdf"

    # Even AFTER an earlier generated PDF exists in the conversation, general Q&A stays in Chat
    fake_prev = {"file_id": 99, "file_format": "pdf", "topic": "Python", "page_count": 5}
    assert resolve_document_intent_safely("Explain COCOMO in detail.", has_selected_docs=True, previous_doc=fake_prev) is None
    assert resolve_document_intent_safely("Give me more information on Spiral risk management. Do not generate a PDF.", has_selected_docs=True, previous_doc=fake_prev) is None

    # Explicit revision on the previously generated PDF still works
    rev = resolve_document_intent_safely("Increase the PDF to 7 pages.", has_selected_docs=False, previous_doc=fake_prev)
    assert rev is not None and rev["is_revision"] is True and rev["count"] == 7

    # End-to-end uploaded PDF RAG chat answer with page citations and ZERO GeneratedFile created
    captured_prompts = []

    class FakeRagChatProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            captured_prompts.append(messages[0]["content"])
            if isinstance(metadata_out, dict):
                metadata_out["actual_model"] = model
            yield "The Spiral model combines iterative prototyping with risk management (Page 2)."

    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": FakeRagChatProvider())

    with SessionLocal() as db:
        _, user = register_account(db, username="rag_fix_u", email="ragfix@example.com", full_name="RF", password="Password123!")
        doc = upload_user_document(db, user["id"], "sepm_notes.pdf", _make_two_page_pdf())

        conv, umsg, eff = prepare_turn_messages(
            db,
            user_id=user["id"],
            conversation_id=None,
            prompt="From the uploaded PDF, give me key points about the Spiral model. Do not generate a PDF.",
        )
        route_info = classify_turn_route(
            db,
            user_id=user["id"],
            conversation_id=conv.id,
            prompt=eff,
            has_selected_docs=True,
        )
        assert route_info["route"] == "chat"

        out_meta = {}
        reply = "".join(
            stream_gemini_reply(
                db,
                user_id=user["id"],
                conversation_id=conv.id,
                user_message_id=umsg.id,
                prompt=eff,
                document_ids=[doc["id"]],
                result_out=out_meta,
            )
        )
        assert "Spiral model" in reply
        assert any(c.get("page_number") == 2 and c.get("filename") == "sepm_notes.pdf" for c in out_meta["citations"])
        assert "Spiral model combines iterative prototyping" in captured_prompts[-1]
        assert db.query(GeneratedFile).filter(GeneratedFile.user_id == user["id"]).count() == 0


def test_task2_local_place_intent_filters_geo_and_anti_hallucination(tmp_path: Path, monkeypatch):
    _setup_test_env(tmp_path)

    # Category + Filter extraction across restaurants, cafes, tourist attractions, shopping, parks
    r1 = parse_local_place_intent("Find best budget vegetarian restaurants in Indiranagar, Bengaluru")
    assert r1 is not None
    assert r1["category"] == "restaurant"
    assert "Indiranagar" in r1["location"]
    assert r1["filters"]["vegetarian"] is True
    assert r1["filters"]["budget"] == "budget-friendly"
    assert r1["filters"]["high_rated"] is True

    r2 = parse_local_place_intent("Recommend quiet study cafes with wifi near me")
    assert r2 is not None and r2["category"] == "cafe" and r2["near_me"] is True
    assert r2["filters"]["study_cafe"] is True and r2["filters"]["nearby"] is True

    r3 = parse_local_place_intent("Top family-friendly tourist attractions in Kyoto")
    assert r3 is not None and r3["category"] == "tourist_attraction" and r3["filters"]["family_friendly"] is True

    r4 = parse_local_place_intent("Good shopping malls in Tokyo")
    assert r4 is not None and r4["category"] == "shopping" and "Tokyo" in r4["location"]

    r5 = parse_local_place_intent("Best botanical gardens and parks in Seattle")
    assert r5 is not None and r5["category"] == "park" and "Seattle" in r5["location"]

    # Normal coding / general questions must NOT trigger local_places
    assert parse_local_place_intent("Write a Python binary search function") is None
    assert parse_local_place_intent("Explain how HTTP 503 retries work") is None

    # JSON-LD extraction check
    sample_html = """
    <html><head><script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "CafeOrCoffeeShop",
      "name": "Third Wave Roasters",
      "url": "https://thirdwave.example.org",
      "priceRange": "$$",
      "openingHours": "Mo-Su 08:00-22:00",
      "address": {
        "@type": "PostalAddress",
        "streetAddress": "100 Feet Road, Indiranagar",
        "addressLocality": "Bengaluru"
      },
      "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.6", "reviewCount": "1420"}
    }
    </script></head><body>Coffee shop</body></html>
    """
    extracted = _extract_jsonld_places_from_html(sample_html, "https://guide.example.org/cafes")
    assert len(extracted) == 1
    assert extracted[0]["name"] == "Third Wave Roasters"
    assert extracted[0]["rating"] == "4.6" and extracted[0]["review_count"] == "1420"
    assert "Mo-Su 08:00-22:00" in extracted[0]["opening_hours"]

    # Browser geolocation denied -> awaiting_location=True & no invented results
    denied_res = run_async(
        search_live_local_places(r2, browser_geo={"status": "denied", "reason": "User denied Geolocation"})
    )
    assert denied_res["awaiting_location"] is True
    assert denied_res["places"] == []
    denied_prompt = build_local_places_system_prompt(research=denied_res, filters=r2["filters"])
    assert "Do NOT invent" in denied_prompt and "city" in denied_prompt.lower()

    # Granted browser geolocation -> Nominatim reverse + Search + JSON-LD + Web Research
    async def fake_web_res(query, max_results=5):
        return {
            "available": True,
            "provider": "duckduckgo",
            "results": [
                {
                    "title": "Indiranagar Study Cafes",
                    "url": "https://guide.example.org/cafes",
                    "snippet": "Quiet cafes with fast wifi.",
                    "excerpt": "Third Wave Roasters offers Wi-Fi and power outlets.",
                }
            ],
            "reason": "",
        }

    async def fake_fetch_jsonld(url, default_location=""):
        return _extract_jsonld_places_from_html(sample_html, url, default_location=default_location)

    class FakeGeoTransport(httpx.MockTransport):
        pass

    def osm_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "/reverse" in u:
            return httpx.Response(200, json={"address": {"suburb": "Indiranagar", "city": "Bengaluru", "country": "India"}})
        if "/search" in u:
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "Green Bean Vegetarian Cafe",
                        "display_name": "Green Bean Vegetarian Cafe, 12th Main Rd, Indiranagar, Bengaluru",
                        "lat": "12.9718",
                        "lon": "77.6412",
                        "namedetails": {"name": "Green Bean Vegetarian Cafe"},
                        "extratags": {"diet:vegetarian": "yes", "internet_access": "wlan"},
                    }
                ],
            )
        return httpx.Response(404)

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(lp_mod, "run_web_research", fake_web_res)
    monkeypatch.setattr(lp_mod, "_fetch_jsonld_from_url", fake_fetch_jsonld)
    monkeypatch.setattr(lp_mod.httpx, "AsyncClient", lambda *a, **kw: real_async_client(transport=FakeGeoTransport(osm_handler)))

    granted_res = run_async(
        search_live_local_places(r2, browser_geo={"status": "granted", "lat": 12.9718, "lon": 77.6412})
    )
    assert granted_res["awaiting_location"] is False
    assert "Indiranagar, Bengaluru" in granted_res["location_label"]
    names = [p["name"] for p in granted_res["places"]]
    assert "Third Wave Roasters" in names and "Green Bean Vegetarian Cafe" in names
    green_bean = next(p for p in granted_res["places"] if p["name"] == "Green Bean Vegetarian Cafe")
    assert green_bean["rating"] == "Not verified"
    assert green_bean["review_count"] == "Not verified"
    assert green_bean["price"] == "Unavailable"
    assert green_bean["opening_hours"] == "Not verified"
    assert "google.com/maps/search" in green_bean["maps_url"]
    assert "Green+Bean+Vegetarian+Cafe" in green_bean["maps_url"]
    assert "google.com/maps/search" in granted_res["places"][0]["maps_url"]
    assert "Third+Wave+Roasters" in granted_res["places"][0]["maps_url"]

    prompt_text = build_local_places_system_prompt(research=granted_res, filters=r2["filters"])
    assert "Google Maps averages" in prompt_text and "Not verified" in prompt_text and "Unavailable" in prompt_text


def test_task2_local_places_multiturn_followup_end_to_end(tmp_path: Path, monkeypatch):
    _setup_test_env(tmp_path)
    from app.database.session import SessionLocal

    seen_queries = []

    async def fake_search_places(intent, browser_geo=None):
        seen_queries.append(dict(intent))
        return {
            "available": True,
            "awaiting_location": False,
            "location_label": intent.get("location") or "Bengaluru",
            "category": intent.get("category") or "cafe",
            "filters": intent.get("filters") or {},
            "places": [
                {
                    "name": "Matteo Coffea",
                    "address": "Church Street, Bengaluru",
                    "rating": "4.4",
                    "review_count": "2100",
                    "price": "$$",
                    "opening_hours": "09:00-23:00",
                    "maps_url": "https://www.google.com/maps/search/?api=1&query=Matteo+Coffea+Bengaluru",
                    "website_url": "https://matteocoffea.example.com",
                    "source_url": "https://matteocoffea.example.com",
                }
            ],
            "web_sources": [
                {"title": "Bengaluru Cafes", "url": "https://guide.example.org/blr", "snippet": "Church St cafes."}
            ],
            "reason": "",
        }

    captured_sys = []

    class FakePlacesProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            captured_sys.append(messages[0]["content"])
            if isinstance(metadata_out, dict):
                metadata_out["actual_model"] = model
            yield "**Matteo Coffea** — Church Street, Bengaluru (Rating: 4.4, 2100 reviews)."

    monkeypatch.setattr(chat_svc, "search_live_local_places", fake_search_places)
    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": FakePlacesProvider())

    with SessionLocal() as db:
        _, u = register_account(db, username="places_u", email="places@example.com", full_name="PU", password="Password123!")

        # Turn 1: initial cafe recommendation request
        conv, u1, eff1 = prepare_turn_messages(db, user_id=u["id"], conversation_id=None, prompt="Best cafes in Bengaluru")
        route1 = classify_turn_route(db, user_id=u["id"], conversation_id=conv.id, prompt=eff1)
        assert route1["route"] == "local_places"
        meta1 = {}
        "".join(
            stream_gemini_reply(
                db,
                user_id=u["id"],
                conversation_id=conv.id,
                user_message_id=u1.id,
                prompt=eff1,
                local_intent=route1["local_intent"],
                result_out=meta1,
            )
        )
        assert meta1["local_places"]["location"] == "Bengaluru"
        assert db.query(GeneratedFile).filter(GeneratedFile.user_id == u["id"]).count() == 0

        # Turn 2: follow-up filter preserves location="Bengaluru" + category="cafe"
        _, u2, eff2 = prepare_turn_messages(
            db, user_id=u["id"], conversation_id=conv.id, prompt="Filter for vegetarian study cafes with budget options"
        )
        route2 = classify_turn_route(db, user_id=u["id"], conversation_id=conv.id, prompt=eff2)
        assert route2["route"] == "local_places"
        assert route2["local_intent"]["location"] == "Bengaluru"
        assert route2["local_intent"]["filters"]["vegetarian"] is True
        assert route2["local_intent"]["filters"]["study_cafe"] is True
        assert route2["local_intent"]["filters"]["budget"] == "budget-friendly"

        meta2 = {}
        "".join(
            stream_gemini_reply(
                db,
                user_id=u["id"],
                conversation_id=conv.id,
                user_message_id=u2.id,
                prompt=eff2,
                local_intent=route2["local_intent"],
                result_out=meta2,
            )
        )
        assert len(seen_queries) == 2

        # Turn 3: detail-only follow-up reuses preserved places without re-searching
        _, u3, eff3 = prepare_turn_messages(
            db, user_id=u["id"], conversation_id=conv.id, prompt="Tell me more about the first one and its opening hours"
        )
        route3 = classify_turn_route(db, user_id=u["id"], conversation_id=conv.id, prompt=eff3)
        assert route3["route"] == "local_places"
        assert route3["local_intent"]["detail_only_followup"] is True
        "".join(
            stream_gemini_reply(
                db,
                user_id=u["id"],
                conversation_id=conv.id,
                user_message_id=u3.id,
                prompt=eff3,
                local_intent=route3["local_intent"],
            )
        )
        assert len(seen_queries) == 2
        assert "09:00-23:00" in captured_sys[-1]
        assert db.query(GeneratedFile).filter(GeneratedFile.user_id == u["id"]).count() == 0


def test_local_places_after_pptx_rag_never_inherits_document_citations_and_renders_separate_sections(
    tmp_path: Path, monkeypatch
):
    from pptx import Presentation
    import io
    import ui.message_renderer as mr_mod
    from app.database.session import SessionLocal

    _setup_test_env(tmp_path)

    # Create a real 4-page PPTX containing words like Bengaluru / Page 4 to simulate previous RAG conversation
    prs = Presentation()
    for idx in range(4):
        sl = prs.slides.add_slide(prs.slide_layouts[1])
        sl.shapes.title.text = f"Enterprise Architecture Slide {idx + 1}"
        sl.placeholders[1].text = (
            "Bengaluru vegetarian cafe metrics case study slide four software engineering."
            if idx == 3
            else f"Overview module {idx + 1} system design."
        )
    buf = io.BytesIO()
    prs.save(buf)
    pptx_bytes = buf.getvalue()

    async def fake_search_places(intent, browser_geo=None):
        return {
            "available": True,
            "awaiting_location": False,
            "location_label": "Bengaluru",
            "category": "cafe",
            "filters": {"vegetarian": True},
            "places": [
                {
                    "name": "Green Theory Cafe",
                    "address": "Convent Road, Bengaluru",
                    "rating": "Not verified",
                    "review_count": "Not verified",
                    "price": "Unavailable",
                    "opening_hours": "Not verified",
                    "maps_url": "https://www.google.com/maps/search/?api=1&query=Green+Theory+Cafe+Bengaluru",
                    "website_url": "https://greentheory.example.com",
                    "source_url": "https://greentheory.example.com",
                    "source_type": "OpenStreetMap Nominatim",
                }
            ],
            "web_sources": [
                {
                    "title": "Top Vegetarian Cafes in Bengaluru",
                    "url": "https://guide.example.org/veg-cafes-blr",
                    "snippet": "Green Theory on Convent Road.",
                }
            ],
            "reason": "",
        }

    captured_sys = []

    class FakeMixedProvider:
        last_used_model = "gemini-3.1-flash-lite"

        async def stream_chat(self, model, messages, images_base64=None, metadata_out=None):
            captured_sys.append(messages[0]["content"])
            if isinstance(metadata_out, dict):
                metadata_out["actual_model"] = model
            yield "Grounded reply."

    monkeypatch.setattr(chat_svc, "search_live_local_places", fake_search_places)
    monkeypatch.setattr(chat_svc, "get_active_provider", lambda _p="gemini": FakeMixedProvider())

    with SessionLocal() as db:
        _, u = register_account(db, username="mix_u", email="mix@example.com", full_name="MU", password="Password123!")
        doc = upload_user_document(db, u["id"], "deck.pptx", pptx_bytes)

        # Turn 1: Normal PPTX RAG question MUST keep accurate Page 4 document citation
        conv, u1, eff1 = prepare_turn_messages(
            db, user_id=u["id"], conversation_id=None, prompt="Explain what page 4 of the uploaded PPTX says about Bengaluru."
        )
        r_rag = classify_turn_route(
            db, user_id=u["id"], conversation_id=conv.id, prompt=eff1, has_selected_docs=True
        )
        assert r_rag["route"] == "chat"
        rag_meta = {}
        "".join(
            stream_gemini_reply(
                db,
                user_id=u["id"],
                conversation_id=conv.id,
                user_message_id=u1.id,
                prompt=eff1,
                document_ids=[doc["id"]],
                result_out=rag_meta,
            )
        )
        assert rag_meta["citations"] and rag_meta["citations"][0]["filename"] == "deck.pptx"
        assert rag_meta["citations"][0]["page_number"] == 4

        # Turn 2: Same conversation, with PPTX STILL selected in document_ids!
        # Asking for vegetarian cafes in Bengaluru MUST route to local_places, NEVER emit document citations!
        _, u2, eff2 = prepare_turn_messages(
            db, user_id=u["id"], conversation_id=conv.id, prompt="Recommend vegetarian cafes in Bengaluru"
        )
        r_lp = classify_turn_route(
            db, user_id=u["id"], conversation_id=conv.id, prompt=eff2, has_selected_docs=True
        )
        assert r_lp["route"] == "local_places"

        lp_meta = {}
        "".join(
            stream_gemini_reply(
                db,
                user_id=u["id"],
                conversation_id=conv.id,
                user_message_id=u2.id,
                prompt=eff2,
                document_ids=[doc["id"]],  # Old PPTX still checked in UI!
                local_intent=r_lp["local_intent"],
                result_out=lp_meta,
            )
        )
        assert lp_meta["citations"] == []
        assert "Enterprise Architecture" not in captured_sys[-1]
        assert lp_meta["web_sources"][0]["url"] == "https://guide.example.org/veg-cafes-blr"
        assert lp_meta["local_places"]["places"][0]["name"] == "Green Theory Cafe"

    # Verify UI attachment renderer shows Retrieved Web Sources + Verified Place Map & Official Links,
    # and suppresses Document Citations even if stale citations were somehow present
    expanders_seen = []
    markdowns_seen = []
    captions_seen = []

    class FakeExpander:
        def __init__(self, label):
            expanders_seen.append(label)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(mr_mod.st, "expander", lambda lbl, **kw: FakeExpander(lbl))
    monkeypatch.setattr(mr_mod.st, "markdown", lambda txt, **kw: markdowns_seen.append(txt))
    monkeypatch.setattr(mr_mod.st, "caption", lambda txt, **kw: captions_seen.append(txt))

    mr_mod.render_message_attachments(
        user_id=1,
        msg={
            "id": 999,
            "role": "assistant",
            "metadata": {
                "citations": [{"filename": "deck.pptx", "page_number": 4, "excerpt": "stale"}],
                "web_sources": lp_meta["web_sources"],
                "local_places": lp_meta["local_places"],
            },
        },
    )
    assert any(e.startswith("Retrieved Web Sources") for e in expanders_seen)
    assert any(e.startswith("Verified Place Map & Official Links") for e in expanders_seen)
    assert not any(e.startswith("Document Citations") for e in expanders_seen)
    assert any("Google Maps" in m and "Green+Theory+Cafe+Bengaluru" in m for m in markdowns_seen)
    assert any("Source / Official Link" in m and "https://greentheory.example.com" in m for m in markdowns_seen)
    assert any("Not verified" in c and "Unavailable" in c for c in captions_seen)

    # Confirm normal RAG message DOES still render Document Citations
    expanders_seen.clear()
    mr_mod.render_message_attachments(
        user_id=1,
        msg={
            "id": 1000,
            "role": "assistant",
            "metadata": {"citations": rag_meta["citations"]},
        },
    )
    assert any(e.startswith("Document Citations") for e in expanders_seen)


def test_local_places_resilient_fallbacks_ddg_empty_timeout_ratelimit_and_multi_sentence_location(
    tmp_path: Path, monkeypatch
):
    _setup_test_env(tmp_path)

    # 1. Exact failing prompt must parse city cleanly without trailing sentence instructions
    q_exact = "Recommend 5 vegetarian cafes in Bengaluru. Show their names, available ratings, prices, source links and Google Maps links."
    it_exact = parse_local_place_intent(q_exact)
    assert it_exact is not None
    assert it_exact["location"] == "Bengaluru"
    assert it_exact["category"] == "cafe"
    assert it_exact["filters"]["vegetarian"] is True

    # 2. Primary DuckDuckGo fails (rate limit / timeout) + Lite empty -> Nominatim & Overpass MUST still execute and return real places!
    async def ddg_timeout_or_empty(query, max_results=5):
        return {
            "available": False,
            "provider": "duckduckgo",
            "reason": "Live web search is currently unreachable (ReadTimeout).",
            "results": [],
        }

    async def ddg_lite_rate_limited(query, max_results=5):
        return {
            "available": False,
            "provider": "duckduckgo_lite",
            "reason": "DuckDuckGo rate-limited (429).",
            "results": [],
        }

    def osm_only_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "nominatim.openstreetmap.org/search" in u:
            if request.url.params.get("q") == "Bengaluru":
                return httpx.Response(
                    200,
                    json=[{"lat": "12.9767", "lon": "77.5900", "boundingbox": ["12.83", "13.14", "77.45", "77.78"]}],
                )
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "Gokul Vegetarian",
                        "display_name": "Gokul Vegetarian, Residency Road, Bengaluru",
                        "lat": "12.9710",
                        "lon": "77.6001",
                        "osm_type": "node",
                        "osm_id": 1001,
                        "namedetails": {"name": "Gokul Vegetarian"},
                        "extratags": {"diet:vegetarian": "yes", "opening_hours": "11:00-22:30"},
                    }
                ],
            )
        if "overpass-api.de" in u:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 2002,
                            "lat": 12.9721,
                            "lon": 77.6012,
                            "tags": {
                                "name": "Old Madras Baking Company",
                                "amenity": "cafe",
                                "addr:street": "Saint Mark's Road",
                                "opening_hours": "08:00-23:00",
                                "website": "https://ombc.example.in",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    real_async_client = httpx.AsyncClient
    orig_ddg_lite = lp_mod._search_duckduckgo_lite
    monkeypatch.setattr(lp_mod, "run_web_research", ddg_timeout_or_empty)
    monkeypatch.setattr(lp_mod, "_search_duckduckgo_lite", ddg_lite_rate_limited)
    monkeypatch.setattr(
        lp_mod.httpx,
        "AsyncClient",
        lambda *a, **kw: real_async_client(transport=httpx.MockTransport(osm_only_handler)),
    )

    osm_fallback_res = run_async(search_live_local_places(it_exact))
    assert osm_fallback_res["available"] is True
    assert len(osm_fallback_res["places"]) == 2
    names = [p["name"] for p in osm_fallback_res["places"]]
    assert "Gokul Vegetarian" in names and "Old Madras Baking Company" in names
    # Verified hours kept, missing ratings/prices strictly marked Not verified / Unavailable
    ombc = next(p for p in osm_fallback_res["places"] if p["name"] == "Old Madras Baking Company")
    assert ombc["opening_hours"] == "08:00-23:00"
    assert ombc["rating"] == "Not verified"
    assert ombc["price"] == "Unavailable"
    assert "Old+Madras+Baking+Company" in ombc["maps_url"]
    assert ombc["website_url"] == "https://ombc.example.in"
    gokul = next(p for p in osm_fallback_res["places"] if p["name"] == "Gokul Vegetarian")
    assert gokul["source_url"] == "https://www.openstreetmap.org/node/1001"
    # Generic error prompt must NOT be triggered when usable OSM places exist
    prompt_fb = build_local_places_system_prompt(research=osm_fallback_res, filters=it_exact["filters"])
    assert "did not return verified results" not in prompt_fb
    assert "Gokul Vegetarian" in prompt_fb and "Old Madras Baking Company" in prompt_fb

    # 3. DuckDuckGo primary returns empty list -> DuckDuckGo Lite + Schema.org JSON-LD + OSM combine cleanly
    async def ddg_empty(query, max_results=5):
        return {"available": True, "provider": "duckduckgo", "reason": "", "results": []}

    lite_html = """
    <html><body><table>
      <tr><td><a class="result-link" href="https://vegplaces.example.org/blr">Best Veg Cafes BLR</a></td></tr>
      <tr><td class="result-snippet">Curated list of vegetarian cafes in Bengaluru.</td></tr>
    </table></body></html>
    """
    jsonld_page = """
    <html><head><script type="application/ld+json">
    {"@type": "CafeOrCoffeeShop", "name": "Carrots Restaurant", "address": "Koramangala, Bengaluru", "aggregateRating": {"ratingValue": "4.5", "reviewCount": "890"}, "priceRange": "$$"}
    </script></head><body>Carrots</body></html>
    """

    def multi_provider_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "lite.duckduckgo.com" in u:
            return httpx.Response(200, text=lite_html)
        if "vegplaces.example.org" in u:
            return httpx.Response(200, text=jsonld_page, headers={"content-type": "text/html"})
        return osm_only_handler(request)

    async def fake_fetch_excerpt(url: str) -> str:
        return "Carrots Restaurant serves vegan and vegetarian dishes in Koramangala."

    async def fake_fetch_jsonld(url: str, default_location: str = ""):
        return lp_mod._extract_jsonld_places_from_html(jsonld_page, url, default_location=default_location)

    monkeypatch.setattr(lp_mod, "run_web_research", ddg_empty)
    monkeypatch.setattr(lp_mod, "_search_duckduckgo_lite", orig_ddg_lite)
    monkeypatch.setattr(lp_mod, "fetch_webpage_excerpt", fake_fetch_excerpt)
    monkeypatch.setattr(lp_mod, "_fetch_jsonld_from_url", fake_fetch_jsonld)
    monkeypatch.setattr(
        lp_mod.httpx,
        "AsyncClient",
        lambda *a, **kw: real_async_client(transport=httpx.MockTransport(multi_provider_handler)),
    )

    combined_res = run_async(search_live_local_places(parse_local_place_intent("vegetarian cafes in Bengaluru")))
    assert combined_res["available"] is True
    assert len(combined_res["web_sources"]) == 1
    assert combined_res["web_sources"][0]["url"] == "https://vegplaces.example.org/blr"
    combined_names = [p["name"] for p in combined_res["places"]]
    assert "Carrots Restaurant" in combined_names
    assert "Gokul Vegetarian" in combined_names
    assert "Old Madras Baking Company" in combined_names
