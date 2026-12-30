"""Multimodal Gemini, RAG, Web Research, Flowchart, Image Gen/Edit, and PDF/PPTX orchestration."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Generator, Optional

from sqlalchemy.orm import Session

from app.ai.base_provider import ProviderError, model_supports_vision
from app.ai.prompts import (
    build_system_prompt,
    detect_language_code,
    extract_document_generation_intent,
    is_detailed_answer_request,
    is_flowchart_request,
    is_image_edit_request,
    is_image_generation_request,
    trim_conversation_history,
)
from app.ai.provider_manager import get_active_provider, get_effective_default_model
from app.models.entities import Conversation, GeneratedFile, Message, User
from app.services.documents import retrieve_relevant_chunks
from app.services.file_generation import (
    FileGenerationError,
    generate_pdf_file,
    generate_pptx_file,
)
from app.services.image_generation import ImageGenerationError
from app.services.memory_service import (
    get_relevant_memories,
    update_conversation_summary_if_needed,
)
from app.services.web_research import run_web_research
from core.async_bridge import iter_async_stream, run_async
from services.local_places import (
    build_local_places_system_prompt,
    parse_local_place_intent,
    search_live_local_places,
)
from services.multimodal_service import (
    get_user_image_base64,
    run_image_editing,
    run_image_generation,
)
from services.object_storage import load_persistent_object, save_persistent_object


class ChatOwnershipError(Exception):
    """Raised when a conversation or message is missing or belongs to another account."""


def _is_error_message(msg: Message) -> bool:
    meta = msg.metadata_json if isinstance(msg.metadata_json, dict) else {}
    return bool(meta.get("error"))


def resolve_latest_conversation_document(
    db: Session,
    user_id: int,
    conversation_id: Optional[int],
) -> Optional[dict[str, Any]]:
    if conversation_id is None:
        return None
    conv_file = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.conversation_id == conversation_id, GeneratedFile.user_id == user_id)
        .order_by(GeneratedFile.id.desc())
        .first()
    )
    if conv_file is not None:
        ctx = (
            dict(conv_file.context_json)
            if isinstance(conv_file.context_json, dict)
            else {
                "file_format": conv_file.file_format,
                "title": conv_file.title,
                "topic": conv_file.title,
                "page_count": conv_file.page_count,
                "slide_count": conv_file.slide_count,
            }
        )
        ctx["file_id"] = conv_file.id
        ctx["conversation_id"] = conversation_id
        ctx["file_format"] = conv_file.file_format
        return ctx

    recent = (
        db.query(Message)
        .filter(
            Message.conversation_id == conversation_id,
            Message.user_id == user_id,
            Message.role == "assistant",
        )
        .order_by(Message.id.desc())
        .limit(20)
        .all()
    )
    for msg in recent:
        meta = msg.metadata_json if isinstance(msg.metadata_json, dict) else {}
        gf = meta.get("generated_file") if isinstance(meta.get("generated_file"), dict) else {}
        dc = meta.get("document_context") if isinstance(meta.get("document_context"), dict) else {}
        if gf.get("file_id") or dc.get("file_id"):
            return {**dc, **gf, "file_id": gf.get("file_id") or dc.get("file_id")}
    return None


def resolve_latest_editable_image_id(
    db: Session,
    user_id: int,
    conversation_id: Optional[int],
) -> Optional[int]:
    if conversation_id is None:
        return None
    recent = (
        db.query(Message)
        .filter(Message.conversation_id == conversation_id, Message.user_id == user_id)
        .order_by(Message.id.desc())
        .limit(15)
        .all()
    )
    for msg in recent:
        meta = msg.metadata_json if isinstance(msg.metadata_json, dict) else {}
        img_id = meta.get("image_id") or meta.get("uploaded_image_id")
        if isinstance(img_id, int):
            return img_id
    return None


def resolve_latest_local_place_context(
    db: Session,
    user_id: int,
    conversation_id: Optional[int],
) -> Optional[dict[str, Any]]:
    if conversation_id is None:
        return None
    recent = (
        db.query(Message)
        .filter(
            Message.conversation_id == conversation_id,
            Message.user_id == user_id,
            Message.role == "assistant",
        )
        .order_by(Message.id.desc())
        .limit(10)
        .all()
    )
    for msg in recent:
        meta = msg.metadata_json if isinstance(msg.metadata_json, dict) else {}
        lp = meta.get("local_places")
        if isinstance(lp, dict) and (lp.get("category") or lp.get("places") or lp.get("awaiting_location")):
            return dict(lp)
    return None


_NO_FILE_EXPORT_RE = re.compile(
    r"\b(?:"
    r"(?:do\s+not|don'?t|never|no|avoid|stop)\s+(?:generat(?:e|ing)|creat(?:e|ing)|mak(?:e|ing)|build(?:ing)?|export(?:ing)?|produc(?:e|ing))\s+(?:a\s+|an\s+|any\s+)?(?:pdf|pptx|ppt|power\s*point|presentation|slides?|file|document)s?"
    r"|no\s+(?:pdf|pptx|ppt|power\s*point|presentation|file)(?:\s+needed|\s+please|\s+file)?"
    r"|without\s+(?:generat(?:e|ing)|creat(?:e|ing)|mak(?:e|ing)|export(?:ing)?)\s+(?:a\s+|any\s+)?(?:pdf|pptx|ppt|presentation|file)"
    r"|(?:answer|reply|respond|show|explain)\s+(?:only\s+)?in\s+(?:the\s+)?chat(?:\s+only)?"
    r"|in\s+chat\s+only"
    r"|not\s+(?:as\s+)?a\s+(?:pdf|pptx|ppt|presentation)"
    r")\b",
    re.IGNORECASE,
)

_EXPLICIT_FILE_EXPORT_RE = re.compile(
    r"\b(?:"
    r"(?:create|generate|make|build|prepare|export|compile|produce|give\s+me|write)\s+"
    r"(?:(?:a|an|the|another|new|detailed|comprehensive)\s+)*"
    r"(?:\d{1,2}\s*-?\s*(?:page|slide)s?\s+(?:of\s+|on\s+)?)?"
    r"(?:pdf|pptx|ppt|power\s*point|presentation|slide\s*deck|study\s+guide)"
    r"|(?:convert|turn|export)\s+.*?\s+(?:to|into)\s+(?:a\s+)?(?:pdf|pptx|ppt|power\s*point|presentation|study\s+guide)"
    r"|downloadable\s+(?:pdf|pptx|ppt|presentation)"
    r")\b",
    re.IGNORECASE,
)

_DOCUMENT_QUESTION_CUES_RE = re.compile(
    r"\b(?:"
    r"what|why|how|which|where|who|when|whose"
    r"|summarize|summarise|summary|key\s+points?|main\s+points?|highlights?"
    r"|explain|describe|clarify|elaborate|interpret|compare|contrast"
    r"|find|extract|list|quote|mention(?:ed)?|does\s+(?:this|the)\s+(?:pdf|pptx|ppt|doc|document|file)"
    r"|according\s+to\s+(?:the\s+)?(?:uploaded\s+|attached\s+|selected\s+)?(?:pdf|pptx|ppt|doc|docx|txt|document|file|notes|slides)"
    r"|(?:from|in)\s+(?:the\s+)?(?:uploaded|attached|selected)\s+(?:pdf|pptx|ppt|doc|docx|txt|document|file|notes|slides)"
    r"|on\s+page\s+\d+"
    r")\b",
    re.IGNORECASE,
)

_PREVIOUS_OUTPUT_REVISION_CUE_RE = re.compile(
    r"\b(?:"
    r"(?:in|to|expand|increase|update|revise|modify|regenerate|rebuild)\s+(?:the\s+|it\s+|this\s+)?(?:pdf|pptx|ppt|presentation|slides?|generated\s+(?:document|file))"
    r"|increase\s+(?:it|the\s+(?:pdf|pptx|ppt|presentation|slides?))?\s*(?:to\s+\d+|pages?|slides?)"
    r"|\b\d{1,2}\s*-?\s*(?:pages?|slides?)\b"
    r"|make\s+(?:it|the\s+(?:pdf|pptx|ppt|presentation))\s+(?:more\s+)?(?:detailed|comprehensive|longer|deeper|\d+\s*(?:pages?|slides?))"
    r"|add\s+(?:real[-\s]+world\s+)?(?:examples?|more\s+(?:info|information|details?|content|sections?|chapters?|pages?|slides?)|diagrams?|tables?|exam\s+questions?|conclusion|references)\s+(?:to|in)\s+(?:the\s+)?(?:pdf|pptx|ppt|presentation|slides?)"
    r")\b",
    re.IGNORECASE,
)


def resolve_document_intent_safely(
    prompt: str,
    *,
    has_selected_docs: bool = False,
    previous_doc: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """
    Prevent normal RAG/document Q&A questions and explicit 'chat only / no PDF' requests
    from triggering downloadable PDF/PPTX generation while preserving explicit file creation & revisions.
    """
    cleaned = (prompt or "").strip()
    if not cleaned:
        return None

    # 1. Negative / chat-only overrides always keep response in chat
    if _NO_FILE_EXPORT_RE.search(cleaned):
        return None

    explicit_export = bool(_EXPLICIT_FILE_EXPORT_RE.search(cleaned))

    # 2. Normal document Q&A / RAG questions stay in chat unless explicitly asking to create/convert a file
    if not explicit_export and (has_selected_docs or re.search(r"\b(?:uploaded|attached)\s+(?:pdf|pptx|ppt|doc|docx|txt|document|file|slides)\b", cleaned, re.I)):
        # Allow explicit revision ONLY when a prior generated output exists AND user refers to revising that output file
        if previous_doc and _PREVIOUS_OUTPUT_REVISION_CUE_RE.search(cleaned):
            pass
        elif _DOCUMENT_QUESTION_CUES_RE.search(cleaned) or cleaned.endswith("?"):
            return None
        elif has_selected_docs and not previous_doc:
            return None

    # 3. Protect normal chat questions even after a PDF/PPTX was generated earlier in the conversation
    effective_prev = previous_doc
    if previous_doc and not explicit_export and not _PREVIOUS_OUTPUT_REVISION_CUE_RE.search(cleaned):
        effective_prev = None

    return extract_document_generation_intent(
        cleaned,
        has_sources=has_selected_docs,
        previous_doc=effective_prev,
    )


def classify_turn_route(
    db: Session,
    *,
    user_id: int,
    conversation_id: Optional[int],
    prompt: str,
    image_gen_mode: bool = False,
    has_attached_image: bool = False,
    is_explicit_edit_ref: bool = False,
    has_selected_docs: bool = False,
    coding_mode: bool = False,
) -> dict[str, Any]:
    """Deterministically route a turn BEFORE sending to plain Gemini text chat."""
    cleaned = (prompt or "").strip()
    latest_doc = resolve_latest_conversation_document(db, user_id, conversation_id)
    doc_intent = (
        resolve_document_intent_safely(
            cleaned,
            has_selected_docs=has_selected_docs,
            previous_doc=latest_doc,
        )
        if not coding_mode
        else None
    )
    if doc_intent is not None:
        return {"route": "document", "doc_intent": doc_intent}

    flowchart = is_flowchart_request(cleaned)
    latest_hist_img = resolve_latest_editable_image_id(db, user_id, conversation_id)
    has_ref = has_attached_image or (latest_hist_img is not None)
    if (
        not coding_mode
        and not flowchart
        and has_ref
        and (is_explicit_edit_ref or is_image_edit_request(cleaned, has_reference_image=True))
    ):
        return {"route": "image_edit", "fallback_image_id": latest_hist_img}

    if image_gen_mode and not coding_mode and not flowchart:
        return {"route": "image_gen"}

    latest_place_ctx = resolve_latest_local_place_context(db, user_id, conversation_id)
    local_intent = (
        parse_local_place_intent(cleaned, previous_context=latest_place_ctx)
        if (not coding_mode and not flowchart and not has_attached_image)
        else None
    )
    if local_intent is not None:
        return {"route": "local_places", "local_intent": local_intent}

    if (
        not coding_mode
        and not flowchart
        and not has_attached_image
        and not has_selected_docs
        and is_image_generation_request(cleaned, has_attached_image=False)
    ):
        return {"route": "image_gen"}

    return {"route": "chat", "flowchart_mode": flowchart}


def prepare_turn_messages(
    db: Session,
    *,
    user_id: int,
    conversation_id: Optional[int],
    prompt: str,
    uploaded_image_id: Optional[int] = None,
    edit_message_id: Optional[int] = None,
    regenerate_from_message_id: Optional[int] = None,
    retry_failed_message_id: Optional[int] = None,
) -> tuple[Conversation, Message, str]:
    """Create or resolve the user-owned conversation and user message before running AI."""
    cleaned_prompt = (prompt or "").strip()
    if len(cleaned_prompt) < 1 and regenerate_from_message_id is None and retry_failed_message_id is None:
        raise ValueError("Message cannot be empty.")

    if conversation_id is not None:
        conv = (
            db.query(Conversation)
            .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
            .first()
        )
        if conv is None:
            raise ChatOwnershipError("Conversation not found.")
    else:
        title = cleaned_prompt.splitlines()[0][:65] or "New Conversation"
        conv = Conversation(user_id=user_id, title=title)
        db.add(conv)
        db.commit()
        db.refresh(conv)

    user_msg: Optional[Message] = None
    effective_prompt = cleaned_prompt

    if retry_failed_message_id is not None:
        failed_msg = (
            db.query(Message)
            .filter(
                Message.id == retry_failed_message_id,
                Message.conversation_id == conv.id,
                Message.user_id == user_id,
            )
            .first()
        )
        if failed_msg is not None:
            meta = failed_msg.metadata_json if isinstance(failed_msg.metadata_json, dict) else {}
            retry_uid = meta.get("retry_user_message_id")
            if isinstance(retry_uid, int):
                user_msg = (
                    db.query(Message)
                    .filter(
                        Message.id == retry_uid,
                        Message.conversation_id == conv.id,
                        Message.user_id == user_id,
                        Message.role == "user",
                    )
                    .first()
                )
            db.delete(failed_msg)
            db.commit()
        if user_msg is None:
            user_msg = (
                db.query(Message)
                .filter(
                    Message.conversation_id == conv.id,
                    Message.user_id == user_id,
                    Message.role == "user",
                )
                .order_by(Message.id.desc())
                .first()
            )
        if user_msg is not None:
            effective_prompt = user_msg.content

    elif regenerate_from_message_id is not None:
        target_asst = (
            db.query(Message)
            .filter(
                Message.id == regenerate_from_message_id,
                Message.conversation_id == conv.id,
                Message.user_id == user_id,
                Message.role == "assistant",
            )
            .first()
        )
        if target_asst is None:
            raise ChatOwnershipError("Assistant message not found.")
        db.delete(target_asst)
        db.commit()
        user_msg = (
            db.query(Message)
            .filter(
                Message.conversation_id == conv.id,
                Message.user_id == user_id,
                Message.role == "user",
            )
            .order_by(Message.id.desc())
            .first()
        )
        if user_msg is None:
            raise ChatOwnershipError("Original user prompt not found for regeneration.")
        effective_prompt = user_msg.content

    elif edit_message_id is not None:
        target_user = (
            db.query(Message)
            .filter(
                Message.id == edit_message_id,
                Message.conversation_id == conv.id,
                Message.user_id == user_id,
                Message.role == "user",
            )
            .first()
        )
        if target_user is None:
            raise ChatOwnershipError("Original user message not found.")
        target_user.content = cleaned_prompt
        db.query(Message).filter(
            Message.conversation_id == conv.id,
            Message.id > target_user.id,
        ).delete()
        db.commit()
        db.refresh(target_user)
        user_msg = target_user
        effective_prompt = cleaned_prompt

    else:
        recent = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id, Message.user_id == user_id)
            .order_by(Message.id.desc())
            .limit(2)
            .all()
        )
        if (
            len(recent) == 2
            and _is_error_message(recent[0])
            and recent[1].role == "user"
            and recent[1].content.strip() == cleaned_prompt
        ):
            db.delete(recent[0])
            db.commit()
            user_msg = recent[1]
        else:
            if recent and _is_error_message(recent[0]):
                db.delete(recent[0])
                db.commit()
            user_meta = {"uploaded_image_id": uploaded_image_id} if uploaded_image_id else {}
            user_msg = Message(
                conversation_id=conv.id,
                user_id=user_id,
                role="user",
                content=cleaned_prompt,
                metadata_json=user_meta,
            )
            db.add(user_msg)
            db.commit()
            db.refresh(user_msg)

    if conv.title == "New Conversation" and effective_prompt:
        conv.title = effective_prompt.splitlines()[0][:65] or "New Conversation"
    conv.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(conv)

    return conv, user_msg, effective_prompt


def execute_document_turn(
    db: Session,
    *,
    user_id: int,
    conversation_id: int,
    user_message_id: int,
    doc_intent: dict[str, Any],
    document_ids: Optional[list[int]] = None,
    language: str = "auto",
    model_name: Optional[str] = None,
) -> dict[str, Any]:
    """Generate or revise a PDF/PPTX file via backend file_generation service and persist assistant message."""
    user = db.query(User).filter(User.id == user_id).first()
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if user is None or conv is None:
        raise ChatOwnershipError("Conversation or user not found.")

    fmt = doc_intent.get("format", "pdf")
    try:
        prev_file_id = doc_intent.get("previous_file_id")
        if prev_file_id:
            prev_row = (
                db.query(GeneratedFile)
                .filter(GeneratedFile.id == int(prev_file_id), GeneratedFile.user_id == user_id)
                .first()
            )
            if prev_row is not None and prev_row.stored_path:
                load_persistent_object(
                    db,
                    user_id=user_id,
                    resource_type="generated_file",
                    resource_id=prev_row.id,
                    restore_disk_path=prev_row.stored_path,
                )

        if fmt == "pptx":
            file_res = run_async(
                generate_pptx_file(
                    topic=doc_intent["topic"],
                    current_user=user,
                    db=db,
                    slide_count=doc_intent.get("count") or 10,
                    language=language or "auto",
                    detail_level=doc_intent.get("detail_level") or "balanced",
                    document_ids=document_ids or [],
                    include_diagrams=bool(doc_intent.get("include_diagrams", True)),
                    previous_file_id=doc_intent.get("previous_file_id"),
                    conversation_id=conv.id,
                    follow_up_instructions=doc_intent.get("follow_up_instructions"),
                    previous_context=doc_intent.get("previous_context"),
                    model_override=model_name,
                ),
                timeout=180.0,
            )
        else:
            file_res = run_async(
                generate_pdf_file(
                    topic=doc_intent["topic"],
                    current_user=user,
                    db=db,
                    page_count=doc_intent.get("count") or 8,
                    language=language or "auto",
                    detail_level=doc_intent.get("detail_level") or "balanced",
                    document_ids=document_ids or [],
                    include_diagrams=bool(doc_intent.get("include_diagrams", True)),
                    include_tables=bool(doc_intent.get("include_tables", True)),
                    previous_file_id=doc_intent.get("previous_file_id"),
                    conversation_id=conv.id,
                    follow_up_instructions=doc_intent.get("follow_up_instructions"),
                    previous_context=doc_intent.get("previous_context"),
                    model_override=model_name,
                ),
                timeout=180.0,
            )
        gen_row = (
            db.query(GeneratedFile)
            .filter(GeneratedFile.id == int(file_res["file_id"]), GeneratedFile.user_id == user_id)
            .first()
        )
        if gen_row is not None and gen_row.stored_path and Path(gen_row.stored_path).is_file():
            save_persistent_object(
                db,
                user_id=user_id,
                resource_type="generated_file",
                resource_id=gen_row.id,
                filename=file_res.get("filename") or gen_row.filename,
                mime_type=file_res.get("mime_type") or gen_row.mime_type,
                raw_bytes=Path(gen_row.stored_path).read_bytes(),
            )
        caption = file_res.get("caption") or f"Generated **{file_res['filename']}**."
        asst = Message(
            conversation_id=conv.id,
            user_id=user_id,
            role="assistant",
            content=caption,
            metadata_json={
                "provider": "gemini",
                "model": file_res.get("model") or model_name,
                "generated_file": file_res,
                "document_context": file_res.get("document_context"),
            },
        )
        db.add(asst)
        conv.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(asst)
        return {"ok": True, "assistant_message_id": asst.id, "file": file_res}
    except (FileGenerationError, Exception) as exc:
        err_msg = str(exc)
        err_asst = Message(
            conversation_id=conv.id,
            user_id=user_id,
            role="assistant",
            content=err_msg,
            metadata_json={
                "provider": "gemini",
                "error": True,
                "retry_prompt": doc_intent.get("follow_up_instructions") or doc_intent.get("topic"),
                "retry_user_message_id": user_message_id,
            },
        )
        db.add(err_asst)
        db.commit()
        db.refresh(err_asst)
        return {"ok": False, "error": err_msg, "assistant_message_id": err_asst.id}


def execute_image_turn(
    db: Session,
    *,
    user_id: int,
    conversation_id: int,
    user_message_id: int,
    prompt: str,
    mode: str,
    source_image_id: Optional[int] = None,
) -> dict[str, Any]:
    """Generate or edit an image using Cloudflare Workers AI and persist assistant message."""
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if conv is None:
        raise ChatOwnershipError("Conversation not found.")

    try:
        if mode == "image_edit":
            if source_image_id is None:
                raise ImageGenerationError("Attach or select an image before requesting an image edit.", status_code=400)
            img_res = run_image_editing(db, user_id, prompt, source_image_id=source_image_id)
        else:
            img_res = run_image_generation(db, user_id, prompt)

        caption = img_res.get("caption") or f"Generated image with **{img_res.get('model')}**."
        asst = Message(
            conversation_id=conv.id,
            user_id=user_id,
            role="assistant",
            content=caption,
            metadata_json={
                "provider": "cloudflare",
                "model": img_res.get("model"),
                "image_id": img_res.get("image_id"),
                "source_image_id": img_res.get("source_image_id"),
                "image_model": img_res.get("model"),
                "image_mime_type": img_res.get("mime_type", "image/jpeg"),
                "image_prompt": img_res.get("prompt", prompt),
                "generation_time_ms": img_res.get("generation_time_ms", 0),
            },
        )
        db.add(asst)
        conv.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(asst)
        return {"ok": True, "assistant_message_id": asst.id, "image": img_res}
    except (ImageGenerationError, ValueError, Exception) as exc:
        err_msg = str(exc)
        err_asst = Message(
            conversation_id=conv.id,
            user_id=user_id,
            role="assistant",
            content=err_msg,
            metadata_json={
                "provider": "cloudflare",
                "error": True,
                "retry_prompt": prompt,
                "retry_user_message_id": user_message_id,
            },
        )
        db.add(err_asst)
        db.commit()
        db.refresh(err_asst)
        return {"ok": False, "error": err_msg, "assistant_message_id": err_asst.id}


def stream_gemini_reply(
    db: Session,
    *,
    user_id: int,
    conversation_id: int,
    user_message_id: int,
    prompt: str,
    model_name: Optional[str] = None,
    language: str = "auto",
    response_style: str = "balanced",
    memory_enabled: bool = True,
    coding_mode: bool = False,
    document_ids: Optional[list[int]] = None,
    use_web_research: bool = False,
    attached_image_id: Optional[int] = None,
    local_intent: Optional[dict[str, Any]] = None,
    browser_geo: Optional[dict[str, Any]] = None,
    result_out: Optional[dict[str, Any]] = None,
) -> Generator[str, None, None]:
    """Stream tokens from GeminiProvider with RAG, Web Research, Local Places, Mermaid flowcharts, and Vision."""
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if conv is None:
        raise ChatOwnershipError("Conversation not found.")

    target_model = (model_name or get_effective_default_model()).strip()
    memories = get_relevant_memories(db, user_id, prompt, limit=8) if memory_enabled else []
    detected_lang = detect_language_code(prompt)
    flowchart_mode = is_flowchart_request(prompt)
    effective_style = (
        "detailed"
        if response_style != "concise" and is_detailed_answer_request(prompt)
        else (response_style or "balanced")
    )

    is_local_turn = isinstance(local_intent, dict) and bool(local_intent.get("is_local_request"))

    # Local-place queries must never retrieve or inherit RAG citations from uploaded documents
    if is_local_turn:
        rag_chunks = []
        citations = []
    else:
        rag_chunks = retrieve_relevant_chunks(
            db,
            user_id,
            prompt,
            document_ids or [],
            top_k=5,
        )
        citations = [
            {
                "document_id": c["document_id"],
                "filename": c["filename"],
                "page_number": c["page_number"],
                "excerpt": c["content"][:220],
            }
            for c in rag_chunks
        ]

    web_sources: list[dict] = []
    web_notice = ""
    local_place_context: Optional[dict[str, Any]] = None

    if is_local_turn:
        if local_intent.get("detail_only_followup") and local_intent.get("previous_places"):
            place_research = {
                "available": True,
                "awaiting_location": False,
                "location_label": local_intent.get("location") or "",
                "category": local_intent.get("category") or "general_place",
                "filters": local_intent.get("filters") or {},
                "places": local_intent.get("previous_places") or [],
                "web_sources": list(local_intent.get("previous_web_sources") or []),
                "reason": "",
            }
        else:
            place_research = run_async(
                search_live_local_places(local_intent, browser_geo=browser_geo),
                timeout=30.0,
            )
        web_sources = list(place_research.get("web_sources") or [])
        if place_research.get("reason") and not web_sources:
            web_notice = str(place_research["reason"])
        local_place_context = {
            "category": place_research.get("category"),
            "location": place_research.get("location_label"),
            "filters": place_research.get("filters") or {},
            "awaiting_location": bool(place_research.get("awaiting_location")),
            "places": (place_research.get("places") or [])[:8],
            "web_sources": web_sources[:5],
        }
    elif use_web_research:
        try:
            research = run_async(run_web_research(prompt, max_results=3), timeout=20.0)
            if research.get("available") and not research.get("results"):
                # Condense long conversational questions into focused search terms on empty DDG pass
                import re as _re

                stop = {
                    "what", "is", "the", "are", "when", "where", "who", "how", "why",
                    "in", "on", "at", "for", "of", "to", "a", "an", "and", "or", "with",
                    "mentioned", "current", "briefly", "summarize", "explain", "tell", "me", "about",
                }
                kws = [w for w in _re.findall(r"[A-Za-z0-9.+-]+", prompt) if w.lower() not in stop and len(w) > 1]
                condensed = " ".join(kws[:6]).strip()
                if condensed and condensed.lower() != prompt.strip().lower():
                    research = run_async(run_web_research(condensed, max_results=3), timeout=20.0)
            if research.get("available") and research.get("results"):
                web_sources = research["results"]
            elif research.get("available"):
                web_notice = research.get("reason") or "No matching web results returned for that query."
            else:
                web_notice = research.get("reason") or "Web search unavailable."
        except Exception as exc:
            web_notice = f"Web search unavailable: {str(exc)[:140]}"

    images_base64: Optional[list[str]] = None
    vision_warning = ""
    if attached_image_id is not None:
        img_b64 = get_user_image_base64(db, user_id, int(attached_image_id))
        if img_b64:
            if model_supports_vision(target_model):
                images_base64 = [img_b64]
            else:
                vision_warning = (
                    f"The selected model '{target_model}' may not support vision input. "
                    "Switch to a vision-capable Gemini model if image details cannot be read."
                )

    if local_place_context is not None:
        base_local_prompt = build_local_places_system_prompt(
            research=place_research,
            filters=local_place_context.get("filters") or {},
            previous_places=local_intent.get("previous_places") if isinstance(local_intent, dict) else None,
            detail_only_followup=bool(local_intent.get("detail_only_followup")) if isinstance(local_intent, dict) else False,
        )
        mem_notes = "\n".join(f"- {m.get('content', '')}" for m in (memories or [])[:5] if m.get("content"))
        lang_hint = f"\nRespond in language: {language}" if language and language != "auto" else ""
        system_prompt = base_local_prompt + (f"\n\nUser Preferences/Memories:\n{mem_notes}" if mem_notes else "") + lang_hint
    else:
        system_prompt = build_system_prompt(
            language=language or "auto",
            detected_lang=detected_lang,
            response_style=effective_style,
            coding_mode=coding_mode,
            flowchart_mode=flowchart_mode,
            memories=memories,
            conversation_summary=conv.summary or "",
            rag_chunks=rag_chunks or None,
            web_sources=web_sources or None,
            vision_warning=vision_warning,
        )

    prior_rows = (
        db.query(Message)
        .filter(
            Message.conversation_id == conv.id,
            Message.user_id == user_id,
            Message.id < user_message_id,
        )
        .order_by(Message.id.asc())
        .all()
    )
    clean_history = []
    skip_prev_user_rag = False
    for r in reversed(prior_rows):
        if _is_error_message(r):
            continue
        rmeta = r.metadata_json if isinstance(r.metadata_json, dict) else {}
        if is_local_turn:
            # Exclude previous RAG document Q&A turns from leaking into local-place context
            if r.role == "assistant" and rmeta.get("citations"):
                skip_prev_user_rag = True
                continue
            if r.role == "user" and skip_prev_user_rag:
                skip_prev_user_rag = False
                continue
        clean_history.append(r)
    clean_history.reverse()
    trimmed = trim_conversation_history(clean_history, max_messages=14, max_chars=9000)

    llm_messages = [{"role": "system", "content": system_prompt}]
    for item in trimmed:
        role = item["role"] if isinstance(item, dict) else item.role
        content = item["content"] if isinstance(item, dict) else item.content
        llm_messages.append({"role": role, "content": content})
    llm_messages.append({"role": "user", "content": prompt})

    provider = get_active_provider("gemini")
    meta_out: dict[str, Any] = {}
    emitted_parts: list[str] = []
    stream_error: Optional[str] = None
    completed = False

    try:
        async_gen = provider.stream_chat(
            target_model,
            llm_messages,
            images_base64=images_base64,
            metadata_out=meta_out,
        )
        for token in iter_async_stream(async_gen):
            if token:
                emitted_parts.append(token)
                yield token
        completed = True
    except ProviderError as exc:
        stream_error = str(exc)
    except Exception as exc:
        stream_error = f"Unexpected chat error: {str(exc)[:220]}"
    finally:
        full_text = "".join(emitted_parts).strip()
        actual_model = str(meta_out.get("actual_model") or getattr(provider, "last_used_model", "") or target_model)
        fallback_used = bool(meta_out.get("fallback_used", False))

        if completed and full_text:
            asst_msg = Message(
                conversation_id=conv.id,
                user_id=user_id,
                role="assistant",
                content=full_text,
                metadata_json={
                    "provider": "gemini",
                    "model": actual_model,
                    "fallback_used": fallback_used,
                    "flowchart_mode": flowchart_mode,
                    "citations": citations,
                    "web_sources": web_sources,
                    "web_notice": web_notice,
                    **({"local_places": local_place_context} if local_place_context is not None else {}),
                },
            )
            db.add(asst_msg)
            conv.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(asst_msg)
            update_conversation_summary_if_needed(db, conv)
            if isinstance(result_out, dict):
                result_out.update(
                    {
                        "ok": True,
                        "assistant_message_id": asst_msg.id,
                        "model": actual_model,
                        "fallback_used": fallback_used,
                        "citations": citations,
                        "web_sources": web_sources,
                        **({"local_places": local_place_context} if local_place_context is not None else {}),
                    }
                )
        elif full_text and not completed:
            stopped_suffix = f"\n\n*[{stream_error}]*" if stream_error else "\n\n*[Generation stopped]*"
            asst_msg = Message(
                conversation_id=conv.id,
                user_id=user_id,
                role="assistant",
                content=f"{full_text}{stopped_suffix}",
                metadata_json={
                    "provider": "gemini",
                    "model": actual_model,
                    "stopped": True,
                    "citations": citations,
                    "web_sources": web_sources,
                    **({"local_places": local_place_context} if local_place_context is not None else {}),
                    **({"error_note": stream_error} if stream_error else {}),
                },
            )
            db.add(asst_msg)
            db.commit()
            db.refresh(asst_msg)
            if isinstance(result_out, dict):
                result_out.update({"ok": False, "stopped": True, "error": stream_error or "Stopped"})
        else:
            err_msg = stream_error or "Gemini returned an empty response. Please retry."
            err_asst = Message(
                conversation_id=conv.id,
                user_id=user_id,
                role="assistant",
                content=err_msg,
                metadata_json={
                    "provider": "gemini",
                    "model": target_model,
                    "error": True,
                    "retry_prompt": prompt,
                    "retry_user_message_id": user_message_id,
                },
            )
            db.add(err_asst)
            db.commit()
            db.refresh(err_asst)
            if isinstance(result_out, dict):
                result_out.update(
                    {
                        "ok": False,
                        "error": err_msg,
                        "error_message_id": err_asst.id,
                    }
                )
            yield f"\n\n> **Error:** {err_msg}"
