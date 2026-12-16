import base64
import inspect
import json
import re
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.ai.adapter import ModelAdapterError, get_model_adapter, model_supports_vision
from app.ai.provider_manager import get_active_provider, get_effective_default_model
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
from app.config import get_settings
from app.database.session import get_db
from app.models.entities import (
    Conversation,
    GeneratedFile,
    Message,
    UploadedImage,
    User,
    UserSettings,
)
from app.schemas.api_schemas import ChatStreamRequest, ConversationOut
from app.security.auth import get_current_user
from app.security.guards import enforce_rate_limit
from app.services.documents import retrieve_relevant_chunks
from app.services.file_generation import (
    FileGenerationError,
    generate_pdf_file,
    generate_pptx_file,
)
from app.services.image_generation import (
    ImageGenerationError,
    edit_image_with_cloudflare,
    generate_image_with_cloudflare,
)
from app.services.memory_service import (
    get_relevant_memories,
    update_conversation_summary_if_needed,
)
from app.services.web_research import run_web_research

router = APIRouter(prefix="/chat", tags=["Chat"], dependencies=[Depends(enforce_rate_limit)])


def _ndjson(payload: dict) -> str:
    return json.dumps(payload, default=str) + "\n"


def _extract_image_tool_prompt(raw_text: str) -> str | None:
    """Detect hallucinated image tool-call JSON (e.g. dalle.text2im) and extract its prompt."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None
    fence_match = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if not (cleaned.startswith("{") and cleaned.endswith("}")):
        return None
    try:
        obj = json.loads(cleaned)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    action = str(obj.get("action") or "").strip().lower()
    if action not in ("dalle.text2im", "text2im", "dalle", "image_generation", "generate_image"):
        return None
    action_input = obj.get("action_input")
    if isinstance(action_input, str):
        try:
            action_input = json.loads(action_input)
        except Exception:
            if action_input.strip():
                return action_input.strip()
    if isinstance(action_input, dict):
        p = str(action_input.get("prompt") or action_input.get("query") or "").strip()
        if p:
            return p
    p = str(obj.get("prompt") or "").strip()
    return p or None


@router.post("/stream")
async def stream_chat(
    payload: ChatStreamRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    settings_cfg = get_settings()
    user_settings = (
        db.query(UserSettings).filter(UserSettings.user_id == current_user.id).first()
    )
    model_name = (
        payload.model
        or (get_effective_default_model(payload.provider) if payload.provider else None)
        or (user_settings.preferred_model if user_settings else None)
        or get_effective_default_model(payload.provider)
    )

    # Resolve or create conversation
    if payload.conversation_id:
        conv = (
            db.query(Conversation)
            .filter(
                Conversation.id == payload.conversation_id,
                Conversation.user_id == current_user.id,
            )
            .first()
        )
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found.")
    else:
        title_preview = payload.message.strip().splitlines()[0][:65] or "New Conversation"
        conv = Conversation(user_id=current_user.id, title=title_preview)
        db.add(conv)
        db.commit()
        db.refresh(conv)

        # If client supplied inline prior turns (e.g. continuing after local file/image generation
        # or recovering from a stale conversation ID), seed them safely into the new backend thread.
        if payload.inline_history:
            for item in payload.inline_history[-14:]:
                if not isinstance(item, dict):
                    continue
                role = str(item.get("role") or "").strip().lower()
                text = str(item.get("content") or "").strip()
                if role in ("user", "assistant") and text:
                    db.add(
                        Message(
                            conversation_id=conv.id,
                            user_id=current_user.id,
                            role=role,
                            content=text[:12000],
                            metadata_json={},
                        )
                    )
            db.commit()

    # Handle edit or regenerate
    user_message: Message | None = None
    created_new_user_msg = False
    if payload.edit_message_id:
        target = (
            db.query(Message)
            .filter(
                Message.id == payload.edit_message_id,
                Message.conversation_id == conv.id,
                Message.user_id == current_user.id,
                Message.role == "user",
            )
            .first()
        )
        if not target:
            raise HTTPException(status_code=404, detail="Original user message not found.")
        target.content = payload.message.strip()
        db.query(Message).filter(
            Message.conversation_id == conv.id,
            Message.id > target.id,
        ).delete()
        db.commit()
        user_message = target
    elif payload.regenerate_from_message_id:
        old_assistant = (
            db.query(Message)
            .filter(
                Message.id == payload.regenerate_from_message_id,
                Message.conversation_id == conv.id,
                Message.user_id == current_user.id,
                Message.role == "assistant",
            )
            .first()
        )
        if old_assistant:
            db.delete(old_assistant)
            db.commit()
        user_message = (
            db.query(Message)
            .filter(
                Message.conversation_id == conv.id,
                Message.user_id == current_user.id,
                Message.role == "user",
            )
            .order_by(Message.id.desc())
            .first()
        )
    else:
        user_message = Message(
            conversation_id=conv.id,
            user_id=current_user.id,
            role="user",
            content=payload.message.strip(),
            metadata_json={"image_id": payload.image_id} if payload.image_id else {},
        )
        db.add(user_message)
        db.commit()
        db.refresh(user_message)
        created_new_user_msg = True

    # Image handling
    images_base64: list[str] | None = None
    vision_warning = ""
    attached_img_row: UploadedImage | None = None
    attached_img_bytes: bytes | None = None
    if payload.image_id:
        img_row = (
            db.query(UploadedImage)
            .filter(
                UploadedImage.id == payload.image_id,
                UploadedImage.user_id == current_user.id,
            )
            .first()
        )
        if not img_row:
            raise HTTPException(status_code=404, detail="Uploaded image not found.")
        attached_img_row = img_row
        img_path = Path(img_row.stored_path)
        if img_path.exists():
            attached_img_bytes = img_path.read_bytes()
        if not model_supports_vision(model_name):
            vision_warning = (
                f"The selected model '{model_name}' does not support image/vision input. "
                "Please select a multimodal Gemini model such as gemini-3.5-flash-lite."
            )
        elif attached_img_bytes is not None:
            b64 = base64.b64encode(attached_img_bytes).decode("ascii")
            images_base64 = [b64]

    # RAG retrieval (server documents + optional inline browser-extracted chunks)
    rag_chunks = retrieve_relevant_chunks(
        db=db,
        user_id=current_user.id,
        query=payload.message,
        document_ids=payload.document_ids,
        top_k=5,
    )
    if not rag_chunks and payload.inline_rag_chunks:
        for ch in payload.inline_rag_chunks[:6]:
            if isinstance(ch, dict) and ch.get("content"):
                rag_chunks.append(
                    {
                        "document_id": ch.get("document_id", 0),
                        "filename": str(ch.get("filename") or "document")[:160],
                        "page_number": ch.get("page_number"),
                        "chunk_index": ch.get("chunk_index", 0),
                        "content": str(ch.get("content"))[:2000],
                    }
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

    # Modular Web Research
    web_sources = []
    web_notice = ""
    if payload.use_web_research:
        research = await run_web_research(payload.message, max_results=3)
        if research["available"] and research["results"]:
            web_sources = research["results"]
        else:
            web_notice = research.get("reason") or "Web search unavailable."

    # Long-term memory retrieval (backend DB + optional client memories)
    memories = []
    if not user_settings or user_settings.memory_enabled:
        memories = list(get_relevant_memories(db, current_user.id, payload.message, limit=8))
        if payload.inline_memories:
            existing_contents = {
                (m.get("content", "") if isinstance(m, dict) else getattr(m, "content", ""))
                for m in memories
            }
            for im in payload.inline_memories[:8]:
                if isinstance(im, dict) and im.get("content") and im.get("content") not in existing_contents:
                    memories.append(
                        {
                            "category": str(im.get("category") or "preference")[:40],
                            "content": str(im.get("content"))[:500],
                        }
                    )

    detected_lang = detect_language_code(payload.message)
    flowchart_mode = is_flowchart_request(payload.message)
    latest_conv_doc = None
    prev_file_row = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.conversation_id == conv.id, GeneratedFile.user_id == current_user.id)
        .order_by(GeneratedFile.id.desc())
        .first()
    )
    if prev_file_row is not None:
        latest_conv_doc = (
            dict(prev_file_row.context_json)
            if isinstance(prev_file_row.context_json, dict)
            else {
                "file_id": prev_file_row.id,
                "file_format": prev_file_row.file_format,
                "title": prev_file_row.title,
                "topic": prev_file_row.title,
                "page_count": prev_file_row.page_count,
                "slide_count": prev_file_row.slide_count,
            }
        )
        latest_conv_doc["file_id"] = prev_file_row.id
        latest_conv_doc["file_format"] = prev_file_row.file_format
    else:
        recent_assistants = (
            db.query(Message)
            .filter(
                Message.conversation_id == conv.id,
                Message.user_id == current_user.id,
                Message.role == "assistant",
            )
            .order_by(Message.id.desc())
            .limit(15)
            .all()
        )
        for hist_m in recent_assistants:
            meta = hist_m.metadata_json if isinstance(hist_m.metadata_json, dict) else {}
            gf = meta.get("generated_file") if isinstance(meta.get("generated_file"), dict) else {}
            dc = meta.get("document_context") if isinstance(meta.get("document_context"), dict) else {}
            if gf.get("file_id") or dc.get("file_id"):
                latest_conv_doc = {**dc, **gf, "file_id": gf.get("file_id") or dc.get("file_id")}
                break

    doc_gen_intent = extract_document_generation_intent(
        payload.message,
        has_sources=bool(payload.document_ids or payload.inline_rag_chunks),
        previous_doc=latest_conv_doc,
    )
    image_edit_mode = bool(
        attached_img_row is not None
        and attached_img_bytes is not None
        and not payload.coding_mode
        and not flowchart_mode
        and is_image_edit_request(payload.message, has_reference_image=True)
    )
    image_gen_mode = (
        not image_edit_mode
        and not images_base64
        and not payload.coding_mode
        and not flowchart_mode
        and not rag_chunks
        and is_image_generation_request(payload.message, has_attached_image=bool(images_base64))
    )
    effective_style = (
        "detailed"
        if is_detailed_answer_request(payload.message)
        else payload.response_style
    )
    system_prompt = build_system_prompt(
        language=payload.language,
        detected_lang=detected_lang,
        response_style=effective_style,
        coding_mode=payload.coding_mode,
        flowchart_mode=flowchart_mode,
        memories=memories,
        conversation_summary=conv.summary,
        rag_chunks=rag_chunks,
        web_sources=web_sources,
        vision_warning=vision_warning,
    )

    history_rows = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.id.asc())
        .all()
    )
    history_messages = trim_conversation_history(history_rows)
    llm_messages = [{"role": "system", "content": system_prompt}, *history_messages]

    adapter = (
        get_active_provider(payload.provider)
        if payload.provider
        else get_model_adapter()
    )

    async def event_generator():
        yield _ndjson(
            {
                "type": "meta",
                "conversation": ConversationOut.model_validate(conv).model_dump(mode="json"),
                "user_message_id": user_message.id if user_message else None,
                "citations": citations,
                "web_sources": [
                    {"title": s["title"], "url": s["url"]} for s in web_sources
                ],
                "detected_language": detected_lang,
            }
        )

        if vision_warning and not images_base64:
            notice = (
                f"> **Vision Capability Notice:** Selected model `{model_name}` does not support image understanding. "
                "Please select a multimodal Gemini model (for example `gemini-3.5-flash-lite`) in Settings to analyze uploaded images.\n\n"
            )
            yield _ndjson({"type": "token", "content": notice})
            collected = [notice]
        elif web_notice:
            notice = f"> **Web Research Status:** {web_notice}\n\n"
            yield _ndjson({"type": "token", "content": notice})
            collected = [notice]
        else:
            collected = []

        async def _emit_cloudflare_result(img_res: dict, prompt_used: str):
            caption = img_res.get("caption") or f"Generated with **{img_res['model']}**."
            img_meta = {
                "provider": "cloudflare",
                "image_id": img_res.get("image_id"),
                "source_image_id": img_res.get("source_image_id"),
                "generated_image_url": img_res.get("image_data_url") or img_res.get("image_url"),
                "image_url": img_res.get("image_url"),
                "image_model": img_res.get("model"),
                "image_mime_type": img_res.get("mime_type", "image/jpeg"),
                "image_prompt": img_res.get("prompt", prompt_used),
                "generation_time_ms": img_res.get("generation_time_ms", 0),
                "model": img_res.get("model"),
            }
            assistant_msg = Message(
                conversation_id=conv.id,
                user_id=current_user.id,
                role="assistant",
                content=caption,
                metadata_json=img_meta,
            )
            db.add(assistant_msg)
            db.commit()
            db.refresh(assistant_msg)
            yield _ndjson({"type": "image", **img_res, "assistant_message_id": assistant_msg.id})
            yield _ndjson({"type": "token", "content": caption})
            yield _ndjson(
                {
                    "type": "done",
                    "assistant_message_id": assistant_msg.id,
                    "full_content": caption,
                    "model": img_res.get("model"),
                    "fallback_used": False,
                    "citations": [],
                    "web_sources": [],
                }
            )

        async def _stream_cloudflare_image(image_prompt: str):
            try:
                img_res = await generate_image_with_cloudflare(
                    prompt=image_prompt,
                    current_user=current_user,
                    db=db,
                )
            except ImageGenerationError as exc:
                if created_new_user_msg and user_message is not None:
                    try:
                        db.delete(user_message)
                        db.commit()
                    except Exception:
                        db.rollback()
                yield _ndjson({"type": "error", "message": str(exc)})
                return

            async for event_line in _emit_cloudflare_result(img_res, image_prompt):
                yield event_line

        async def _stream_cloudflare_image_edit(edit_prompt: str):
            try:
                img_res = await edit_image_with_cloudflare(
                    prompt=edit_prompt,
                    source_bytes=attached_img_bytes or b"",
                    source_mime=(attached_img_row.mime_type if attached_img_row else "image/png"),
                    current_user=current_user,
                    db=db,
                    source_image_id=(attached_img_row.id if attached_img_row else None),
                )
            except ImageGenerationError as exc:
                if created_new_user_msg and user_message is not None:
                    try:
                        db.delete(user_message)
                        db.commit()
                    except Exception:
                        db.rollback()
                yield _ndjson({"type": "error", "message": str(exc)})
                return

            async for event_line in _emit_cloudflare_result(img_res, edit_prompt):
                yield event_line

        if doc_gen_intent and not payload.coding_mode:
            try:
                inline_src = [
                    {
                        "filename": c.get("filename"),
                        "page_number": c.get("page_number"),
                        "content": c.get("content"),
                    }
                    for c in (rag_chunks or [])
                ]
                if doc_gen_intent["format"] == "pptx":
                    f_res = await generate_pptx_file(
                        topic=doc_gen_intent["topic"],
                        current_user=current_user,
                        db=db,
                        slide_count=doc_gen_intent["count"],
                        language=payload.language,
                        detail_level=doc_gen_intent["detail_level"],
                        document_ids=payload.document_ids,
                        inline_sources=inline_src,
                        include_diagrams=doc_gen_intent["include_diagrams"],
                        previous_file_id=doc_gen_intent.get("previous_file_id"),
                        conversation_id=conv.id,
                        follow_up_instructions=doc_gen_intent.get("follow_up_instructions"),
                        previous_context=doc_gen_intent.get("previous_context"),
                        model_override=model_name,
                    )
                else:
                    f_res = await generate_pdf_file(
                        topic=doc_gen_intent["topic"],
                        current_user=current_user,
                        db=db,
                        page_count=doc_gen_intent["count"],
                        language=payload.language,
                        detail_level=doc_gen_intent["detail_level"],
                        document_ids=payload.document_ids,
                        inline_sources=inline_src,
                        include_diagrams=doc_gen_intent["include_diagrams"],
                        include_tables=doc_gen_intent["include_tables"],
                        previous_file_id=doc_gen_intent.get("previous_file_id"),
                        conversation_id=conv.id,
                        follow_up_instructions=doc_gen_intent.get("follow_up_instructions"),
                        previous_context=doc_gen_intent.get("previous_context"),
                        model_override=model_name,
                    )
            except FileGenerationError as exc:
                if created_new_user_msg and user_message is not None:
                    try:
                        db.delete(user_message)
                        db.commit()
                    except Exception:
                        db.rollback()
                yield _ndjson({"type": "error", "message": str(exc)})
                return

            f_caption = f_res.get("caption") or f"Generated **{f_res['filename']}**."
            f_msg = Message(
                conversation_id=conv.id,
                user_id=current_user.id,
                role="assistant",
                content=f_caption,
                metadata_json={
                    "generated_file": f_res,
                    "document_context": f_res.get("document_context"),
                    "model": f_res.get("model"),
                },
            )
            db.add(f_msg)
            db.commit()
            db.refresh(f_msg)
            yield _ndjson({"type": "file", "file": f_res, "assistant_message_id": f_msg.id})
            yield _ndjson({"type": "token", "content": f_caption})
            yield _ndjson(
                {
                    "type": "done",
                    "assistant_message_id": f_msg.id,
                    "full_content": f_caption,
                    "model": f_res.get("model"),
                    "fallback_used": False,
                    "citations": citations,
                    "web_sources": [],
                }
            )
            return

        if image_edit_mode:
            async for chunk in _stream_cloudflare_image_edit(payload.message.strip()):
                yield chunk
            return

        if image_gen_mode:
            async for chunk in _stream_cloudflare_image(payload.message.strip()):
                yield chunk
            return

        stream_meta: dict = {}
        buffering_tool_check = True
        tool_buffer: list[str] = []
        intercepted_image_prompt: str | None = None
        try:
            sig = inspect.signature(adapter.stream_chat)
            kwargs = {
                "model": model_name,
                "messages": llm_messages,
                "images_base64": images_base64,
            }
            if "metadata_out" in sig.parameters:
                kwargs["metadata_out"] = stream_meta
            async for token in adapter.stream_chat(**kwargs):
                if buffering_tool_check:
                    tool_buffer.append(token)
                    candidate = "".join(tool_buffer).lstrip()
                    if not candidate:
                        continue
                    # Fast path for ordinary prose/markdown: release buffer on first non-JSON character
                    if not (candidate.startswith("{") or candidate.startswith("```")):
                        buffering_tool_check = False
                        flushed = "".join(tool_buffer)
                        tool_buffer.clear()
                        collected.append(flushed)
                        yield _ndjson({"type": "token", "content": flushed})
                        continue
                    extracted = _extract_image_tool_prompt(candidate)
                    if extracted:
                        intercepted_image_prompt = extracted
                        tool_buffer.clear()
                        buffering_tool_check = False
                        break
                    # Release buffer normally if it is large JSON/code that is not a tool-action schema
                    if len(candidate) > 1500 or (
                        len(candidate) > 80
                        and "action" not in candidate.lower()
                        and "text2im" not in candidate.lower()
                    ):
                        buffering_tool_check = False
                        flushed = "".join(tool_buffer)
                        tool_buffer.clear()
                        collected.append(flushed)
                        yield _ndjson({"type": "token", "content": flushed})
                    continue

                collected.append(token)
                yield _ndjson({"type": "token", "content": token})

            if tool_buffer and not intercepted_image_prompt:
                remaining = "".join(tool_buffer)
                extracted = _extract_image_tool_prompt(remaining)
                if extracted:
                    intercepted_image_prompt = extracted
                else:
                    collected.append(remaining)
                    yield _ndjson({"type": "token", "content": remaining})
        except ModelAdapterError as exc:
            if created_new_user_msg and user_message is not None:
                try:
                    db.delete(user_message)
                    db.commit()
                except Exception:
                    db.rollback()
            yield _ndjson({"type": "error", "message": str(exc)})
            return
        except Exception as exc:
            if created_new_user_msg and user_message is not None:
                try:
                    db.delete(user_message)
                    db.commit()
                except Exception:
                    db.rollback()
            yield _ndjson(
                {
                    "type": "error",
                    "message": f"Unexpected streaming error: {str(exc)}",
                }
            )
            return

        if intercepted_image_prompt:
            async for chunk in _stream_cloudflare_image(intercepted_image_prompt):
                yield chunk
            return

        actual_model = stream_meta.get("actual_model") or getattr(adapter, "last_used_model", "") or model_name
        fallback_used = bool(stream_meta.get("fallback_used", False))

        full_text = "".join(collected).strip()
        assistant_msg = Message(
            conversation_id=conv.id,
            user_id=current_user.id,
            role="assistant",
            content=full_text,
            metadata_json={
                "model": actual_model,
                "requested_model": model_name,
                "fallback_used": fallback_used,
                "detected_language": detected_lang,
                "flowchart_mode": flowchart_mode,
                "citations": citations,
                "web_sources": [
                    {"title": s["title"], "url": s["url"]} for s in web_sources
                ],
            },
        )
        db.add(assistant_msg)
        db.commit()
        db.refresh(assistant_msg)

        update_conversation_summary_if_needed(db, conv)

        yield _ndjson(
            {
                "type": "done",
                "assistant_message_id": assistant_msg.id,
                "full_content": full_text,
                "model": actual_model,
                "fallback_used": fallback_used,
                "citations": citations,
                "web_sources": [
                    {"title": s["title"], "url": s["url"]} for s in web_sources
                ],
            }
        )

    return StreamingResponse(
        event_generator(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
