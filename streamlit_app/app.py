"""AIVORA Streamlit Application — Complete Multimodal AI Assistant."""

from __future__ import annotations

import hashlib
import uuid

import streamlit as st

from core.async_bridge import run_async
from core.bootstrap import bootstrap_runtime
from core.session_auth import ensure_active_user
from app.ai.provider_manager import get_active_provider
from app.database.session import SessionLocal
from services.chat_service import (
    ChatOwnershipError,
    classify_turn_route,
    execute_document_turn,
    execute_image_turn,
    prepare_turn_messages,
    stream_gemini_reply,
)
from services.multimodal_service import (
    list_user_documents,
    save_uploaded_image,
    upload_user_document,
)
from services.store import (
    delete_message,
    get_conversation_with_messages,
    get_or_create_settings,
    update_settings,
)
from ui.message_renderer import render_assistant_content_rich, render_message_attachments
from ui.panels import (
    render_account_panel,
    render_documents_panel,
    render_memory_panel,
    render_settings_panel,
)
from ui.sidebar import render_sidebar
from ui.location_component import render_browser_location_requester
from ui.styles import inject_aivora_styles, render_brand_header
from ui.voice_component import render_voice_input_widget, speak_text_browser

st.set_page_config(
    page_title="AIVORA — Think Beyond. Ask Aivora.",
    page_icon="A",
    layout="wide",
    initial_sidebar_state="expanded",
)

SUGGESTED_PROMPTS = [
    ("Visual Flowchart", "Create a flowchart for login authentication."),
    ("AI Image Generation", "Create an image of a futuristic city at night with glowing neon reflections."),
    ("PDF Notes Generation", "Create a 10-page PDF on Software Engineering and Project Management."),
    ("Coding Assistant", "Write a clean Python binary search implementation and explain edge cases."),
]


def probe_gemini_connection(model_name: str, force_refresh: bool = False) -> dict:
    try:
        provider = get_active_provider("gemini")
        return run_async(provider.check_connection(model_name, force_refresh=force_refresh), timeout=20.0)
    except Exception as exc:
        return {
            "provider": "gemini",
            "state": "not_configured",
            "status_color": "red",
            "gemini_available": False,
            "configured_model": model_name,
            "installed_models": [],
            "message": str(exc),
            "instructions": [
                "Add GEMINI_API_KEY in Streamlit secrets or AIVORA/backend/.env and click Retry Gemini Connection.",
            ],
        }


def _execute_turn(
    *,
    user_id: int,
    conversation_id: int | None,
    prompt: str,
    settings: dict,
    selected_doc_ids: list[int],
    coding_mode: bool = False,
    use_web_research: bool = False,
    image_gen_mode: bool = False,
    attached_image_state: dict | None = None,
    edit_message_id: int | None = None,
    regenerate_from_message_id: int | None = None,
    retry_failed_message_id: int | None = None,
) -> None:
    if st.session_state.get("chat_in_flight"):
        return
    st.session_state["chat_in_flight"] = True

    try:
        attached_img_id = int(attached_image_state["image_id"]) if attached_image_state else None
        is_explicit_edit_ref = bool(attached_image_state and attached_image_state.get("is_edit_ref"))

        with SessionLocal() as db:
            conv, user_msg, effective_prompt = prepare_turn_messages(
                db,
                user_id=user_id,
                conversation_id=conversation_id,
                prompt=prompt,
                uploaded_image_id=attached_img_id if (attached_img_id and not is_explicit_edit_ref) else None,
                edit_message_id=edit_message_id,
                regenerate_from_message_id=regenerate_from_message_id,
                retry_failed_message_id=retry_failed_message_id,
            )
            st.session_state["active_conv_id"] = conv.id
            active_conv_id = conv.id
            active_user_msg_id = user_msg.id

            route_info = classify_turn_route(
                db,
                user_id=user_id,
                conversation_id=active_conv_id,
                prompt=effective_prompt,
                image_gen_mode=image_gen_mode,
                has_attached_image=attached_img_id is not None,
                is_explicit_edit_ref=is_explicit_edit_ref,
                has_selected_docs=len(selected_doc_ids) > 0,
                coding_mode=coding_mode,
            )

        if edit_message_id is None and regenerate_from_message_id is None and retry_failed_message_id is None:
            with st.chat_message("user"):
                st.markdown(effective_prompt)

        route = route_info["route"]
        if route == "document":
            doc_intent = route_info["doc_intent"]
            fmt_label = "PowerPoint presentation (.pptx)" if doc_intent["format"] == "pptx" else "PDF document (.pdf)"
            with st.chat_message("assistant"):
                with st.spinner(f"Generating {fmt_label} with AIVORA..."):
                    with SessionLocal() as db:
                        res = execute_document_turn(
                            db,
                            user_id=user_id,
                            conversation_id=active_conv_id,
                            user_message_id=active_user_msg_id,
                            doc_intent=doc_intent,
                            document_ids=selected_doc_ids,
                            language=settings["language"],
                            model_name=settings["preferred_model"],
                        )
                    if not res.get("ok"):
                        st.error(res.get("error", "Document generation failed."))
        elif route in ("image_gen", "image_edit"):
            target_ref_id = attached_img_id or route_info.get("fallback_image_id")
            spinner_txt = (
                "Editing image with Cloudflare FLUX.2 Klein 4B..."
                if route == "image_edit"
                else "Generating image with Cloudflare FLUX Schnell..."
            )
            with st.chat_message("assistant"):
                with st.spinner(spinner_txt):
                    with SessionLocal() as db:
                        res = execute_image_turn(
                            db,
                            user_id=user_id,
                            conversation_id=active_conv_id,
                            user_message_id=active_user_msg_id,
                            prompt=effective_prompt,
                            mode=route,
                            source_image_id=target_ref_id,
                        )
                    if not res.get("ok"):
                        st.error(res.get("error", "Image request failed."))
        else:
            with st.chat_message("assistant"):
                stop_col1, stop_col2 = st.columns([6, 1])
                with stop_col2:
                    st.button("Stop", key="btn_stop_stream", use_container_width=True)
                result_out: dict = {}
                with SessionLocal() as db:
                    gen = stream_gemini_reply(
                        db,
                        user_id=user_id,
                        conversation_id=active_conv_id,
                        user_message_id=active_user_msg_id,
                        prompt=effective_prompt,
                        model_name=settings["preferred_model"],
                        language=settings["language"],
                        response_style=settings["response_style"],
                        memory_enabled=settings["memory_enabled"],
                        coding_mode=coding_mode,
                        document_ids=selected_doc_ids,
                        use_web_research=use_web_research,
                        attached_image_id=attached_img_id,
                        local_intent=route_info.get("local_intent"),
                        browser_geo=st.session_state.get("browser_geo_state"),
                        result_out=result_out,
                    )
                    with stop_col1:
                        streamed_val = st.write_stream(gen)
                if settings.get("voice_auto_speak") and result_out.get("ok") and streamed_val:
                    st.session_state["pending_tts_payload"] = {
                        "text": str(streamed_val),
                        "rate": settings.get("voice_rate", 1.0),
                        "lang": settings.get("language", "auto"),
                    }
    except (ChatOwnershipError, ValueError) as exc:
        st.error(str(exc))
    finally:
        st.session_state["chat_in_flight"] = False
        st.session_state["editing_msg_id"] = None
        st.session_state["attached_image_state"] = None


def _render_chat_workspace(current_user: dict, settings: dict) -> None:
    user_id = int(current_user["id"])
    active_conv_id = st.session_state.get("active_conv_id")

    conv_data = None
    if active_conv_id is not None:
        with SessionLocal() as db:
            conv_data = get_conversation_with_messages(db, user_id, int(active_conv_id))
        if conv_data is None:
            st.session_state["active_conv_id"] = None
            active_conv_id = None

    with SessionLocal() as db:
        user_docs = list_user_documents(db, user_id)

    valid_doc_ids = {d["id"] for d in user_docs}
    selected_doc_ids = [did for did in (st.session_state.get("selected_doc_ids") or []) if did in valid_doc_ids]
    st.session_state["selected_doc_ids"] = selected_doc_ids

    messages = conv_data["messages"] if conv_data else []

    # Trigger any pending TTS playback once cleanly
    tts_job = st.session_state.pop("pending_tts_payload", None)
    if isinstance(tts_job, dict) and tts_job.get("text"):
        speak_text_browser(
            tts_job["text"],
            rate=tts_job.get("rate", 1.0),
            language=tts_job.get("lang", "auto"),
        )

    # Multimodal Toolbar
    t1, t2, t3, t4 = st.columns([1.2, 1.3, 1.3, 3.2])
    coding_mode = t1.toggle("Coding", key="chat_coding_mode")
    use_web = t2.toggle("Web Search", key="chat_web_mode")
    image_gen_mode = t3.toggle("Image Gen", key="chat_imggen_mode")
    t4.caption(
        f"Model: **{settings['preferred_model']}** • Style: **{settings['response_style']}** • "
        f"RAG Docs: **{len(selected_doc_ids)}** • Lang: **{settings['language']}**"
    )

    pending_prompt = st.session_state.pop("queued_prompt", None)

    if not messages and not pending_prompt and st.session_state.get("pending_turn_action") is None:
        st.markdown(
            """
            <div class="aivora-card">
                <span class="aivora-pill">Multimodal Gemini + Cloudflare FLUX + RAG</span>
                <h2 style="margin-top:10px;margin-bottom:6px;">Hello! I'm Aivora. What would you like to explore today?</h2>
                <p style="margin-bottom:0;opacity:0.85;">
                    Ask questions, upload PDFs/DOCX/PPTX for RAG citations, generate flowcharts, create or edit images, speak via microphone, or export multi-page PDF/PPTX documents.
                </p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        p_cols = st.columns(2)
        for idx, (label, prompt_text) in enumerate(SUGGESTED_PROMPTS):
            if p_cols[idx % 2].button(f"{label}: {prompt_text[:52]}...", key=f"sugg_{idx}", use_container_width=True):
                st.session_state["queued_prompt"] = prompt_text
                st.rerun()

    # Render message timeline
    for msg in messages:
        mid = msg["id"]
        role = msg["role"]
        meta = msg.get("metadata") or {}
        is_error = bool(meta.get("error"))

        with st.chat_message(role):
            if st.session_state.get("editing_msg_id") == mid and role == "user":
                with st.form(f"edit_msg_form_{mid}"):
                    edited_text = st.text_area("Edit message", value=msg["content"], key=f"edit_ta_{mid}")
                    ec1, ec2 = st.columns(2)
                    save_edit = ec1.form_submit_button("Save & Regenerate", type="primary")
                    cancel_edit = ec2.form_submit_button("Cancel")
                if save_edit and edited_text.strip():
                    st.session_state["pending_turn_action"] = {
                        "type": "edit",
                        "message_id": mid,
                        "prompt": edited_text.strip(),
                    }
                    st.rerun()
                elif cancel_edit:
                    st.session_state["editing_msg_id"] = None
                    st.rerun()
                continue

            if is_error:
                st.error(msg["content"])
            elif role == "assistant":
                render_assistant_content_rich(msg["content"], theme=settings["theme"], msg_key=str(mid))
            else:
                st.markdown(msg["content"])

            render_message_attachments(user_id=user_id, msg=msg)

            if role == "assistant" and not is_error and meta.get("model"):
                fb_note = " (fallback)" if meta.get("fallback_used") else ""
                st.caption(f"Model: {meta['model']}{fb_note}")

            # Action buttons
            if role == "user":
                ac1, ac2, _ = st.columns([1, 1, 6])
                if ac1.button("Edit", key=f"btn_edit_{mid}"):
                    st.session_state["editing_msg_id"] = mid
                    st.rerun()
                if ac2.button("Delete", key=f"btn_del_msg_{mid}"):
                    with SessionLocal() as db:
                        delete_message(db, user_id, int(active_conv_id), mid)
                    st.rerun()
            else:
                ac1, ac2, ac3, ac4, _ = st.columns([1.2, 1.1, 1.3, 1.1, 3.5])
                if is_error:
                    if ac1.button("Retry", key=f"btn_retry_{mid}", type="primary"):
                        st.session_state["pending_turn_action"] = {
                            "type": "retry",
                            "message_id": mid,
                            "prompt": meta.get("retry_prompt") or "",
                        }
                        st.rerun()
                else:
                    if ac1.button("Regenerate", key=f"btn_regen_{mid}"):
                        st.session_state["pending_turn_action"] = {
                            "type": "regenerate",
                            "message_id": mid,
                        }
                        st.rerun()
                if ac2.button("Speak", key=f"btn_speak_{mid}"):
                    st.session_state["pending_tts_payload"] = {
                        "text": msg["content"],
                        "rate": settings.get("voice_rate", 1.0),
                        "lang": settings.get("language", "auto"),
                    }
                    st.rerun()
                with ac3.popover("Copy"):
                    st.code(msg["content"], language="markdown")
                if ac4.button("Delete", key=f"btn_del_msg_{mid}"):
                    with SessionLocal() as db:
                        delete_message(db, user_id, int(active_conv_id), mid)
                    st.rerun()

    # Pending Edit / Regenerate / Retry execution
    pending_action = st.session_state.pop("pending_turn_action", None)
    if pending_action:
        atype = pending_action.get("type")
        _execute_turn(
            user_id=user_id,
            conversation_id=active_conv_id,
            prompt=pending_action.get("prompt") or "",
            settings=settings,
            selected_doc_ids=selected_doc_ids,
            coding_mode=coding_mode,
            use_web_research=use_web,
            image_gen_mode=image_gen_mode,
            attached_image_state=st.session_state.get("attached_image_state"),
            edit_message_id=pending_action["message_id"] if atype == "edit" else None,
            regenerate_from_message_id=pending_action["message_id"] if atype == "regenerate" else None,
            retry_failed_message_id=pending_action["message_id"] if atype == "retry" else None,
        )
        st.rerun()

    # Composer Attachments & Voice Input Row
    att_state = st.session_state.get("attached_image_state")
    if att_state:
        bc1, bc2 = st.columns([5, 1])
        tag = "Edit Ref" if att_state.get("is_edit_ref") else "Attached Image"
        bc1.info(f"{tag}: **{att_state.get('filename')}**")
        if bc2.button("Clear", key="btn_clear_att_img"):
            st.session_state["attached_image_state"] = None
            st.rerun()

    with st.expander("Attach File / Image / Voice Microphone", expanded=False):
        ux1, ux2 = st.columns(2)
        with ux1:
            up_doc = st.file_uploader(
                "Quick Attach Document (PDF, DOCX, PPTX, TXT)",
                type=["pdf", "docx", "pptx", "txt"],
                key="inline_doc_upload",
            )
            if up_doc is not None:
                raw_d = up_doc.getvalue()
                d_hash = hashlib.sha256(raw_d).hexdigest()
                if st.session_state.get("_last_inline_doc_hash") != d_hash:
                    st.session_state["_last_inline_doc_hash"] = d_hash
                    try:
                        with SessionLocal() as db:
                            doc_res = upload_user_document(db, user_id, up_doc.name, raw_d)
                        if doc_res["id"] not in selected_doc_ids:
                            selected_doc_ids.append(doc_res["id"])
                            st.session_state["selected_doc_ids"] = selected_doc_ids
                        st.session_state["flash_success"] = f"Document '{doc_res['filename']}' indexed for RAG."
                        st.rerun()
                    except Exception as exc:
                        st.error(getattr(exc, "detail", str(exc)))

            up_img = st.file_uploader(
                "Attach Image (Vision or Image Editing)",
                type=["png", "jpg", "jpeg", "webp"],
                key="inline_img_upload",
            )
            if up_img is not None:
                raw_i = up_img.getvalue()
                i_hash = hashlib.sha256(raw_i).hexdigest()
                if st.session_state.get("_last_inline_img_hash") != i_hash:
                    st.session_state["_last_inline_img_hash"] = i_hash
                    try:
                        with SessionLocal() as db:
                            img_saved = save_uploaded_image(db, user_id, up_img.name, raw_i)
                        st.session_state["attached_image_state"] = {
                            "image_id": img_saved["id"],
                            "filename": img_saved["filename"],
                            "mime_type": img_saved["mime_type"],
                            "is_edit_ref": False,
                        }
                        st.rerun()
                    except Exception as exc:
                        st.error(getattr(exc, "detail", str(exc)))

        with ux2:
            transcript = render_voice_input_widget(
                language=settings.get("language", "auto"),
                model_name=settings.get("preferred_model", ""),
            )
            if transcript:
                st.session_state["voice_draft"] = transcript
            if st.session_state.get("voice_draft"):
                with st.form("voice_send_form"):
                    v_text = st.text_input("Transcribed Speech (edit or send)", value=st.session_state["voice_draft"])
                    vc1, vc2 = st.columns(2)
                    v_send = vc1.form_submit_button("Send Voice Prompt", type="primary")
                    v_clr = vc2.form_submit_button("Discard")
                if v_send and v_text.strip():
                    st.session_state.pop("voice_draft", None)
                    st.session_state["queued_prompt"] = v_text.strip()
                    st.rerun()
                elif v_clr:
                    st.session_state.pop("voice_draft", None)
                    st.rerun()

    pending_geo = st.session_state.get("pending_geo_turn")
    if isinstance(pending_geo, dict):
        nonce = st.session_state.get("geo_request_nonce") or "geo1"
        st.info(f"Checking browser location for: **{pending_geo.get('prompt', '')}** (allow location in browser popup, or click **Enter City Instead** / type your city below).")
        geo_val = render_browser_location_requester(request_id=nonce, auto_request=True)
        if isinstance(geo_val, dict) and geo_val.get("status"):
            st.session_state["browser_geo_state"] = geo_val
            st.session_state.pop("pending_geo_turn", None)
            st.session_state.pop("geo_request_nonce", None)
            _execute_turn(
                user_id=user_id,
                conversation_id=pending_geo.get("conversation_id"),
                prompt=pending_geo["prompt"],
                settings=settings,
                selected_doc_ids=pending_geo.get("selected_doc_ids") or [],
                coding_mode=bool(pending_geo.get("coding_mode")),
                use_web_research=bool(pending_geo.get("use_web_research")),
                image_gen_mode=bool(pending_geo.get("image_gen_mode")),
                attached_image_state=pending_geo.get("attached_image_state"),
            )
            st.rerun()

    chat_input_text = st.chat_input(
        "Message AIVORA... (ask a question, find places, request a flowchart, image, or PDF/PPTX)",
        key="aivora_chat_input",
    )
    prompt_to_send = pending_prompt or chat_input_text
    if prompt_to_send and prompt_to_send.strip():
        cleaned_send = prompt_to_send.strip()
        if isinstance(pending_geo, dict):
            # User typed a manual city/follow-up instead of waiting on browser geolocation popup
            st.session_state.pop("pending_geo_turn", None)
            st.session_state.pop("geo_request_nonce", None)
            st.session_state["browser_geo_state"] = {"status": "denied", "reason": "User entered location manually."}
            cleaned_send = f"{pending_geo['prompt']} (Location: {cleaned_send})"

        att_now = st.session_state.get("attached_image_state")
        with SessionLocal() as db:
            pre_route = classify_turn_route(
                db,
                user_id=user_id,
                conversation_id=active_conv_id,
                prompt=cleaned_send,
                image_gen_mode=image_gen_mode,
                has_attached_image=bool(att_now),
                is_explicit_edit_ref=bool(att_now and att_now.get("is_edit_ref")),
                has_selected_docs=len(selected_doc_ids) > 0,
                coding_mode=coding_mode,
            )
        pre_local = pre_route.get("local_intent") or {}
        if (
            pre_route.get("route") == "local_places"
            and pre_local.get("near_me")
            and not pre_local.get("location")
            and st.session_state.get("browser_geo_state") is None
        ):
            st.session_state["pending_geo_turn"] = {
                "conversation_id": active_conv_id,
                "prompt": cleaned_send,
                "selected_doc_ids": list(selected_doc_ids),
                "coding_mode": coding_mode,
                "use_web_research": use_web,
                "image_gen_mode": image_gen_mode,
                "attached_image_state": att_now,
            }
            st.session_state["geo_request_nonce"] = uuid.uuid4().hex[:8]
            st.rerun()

        _execute_turn(
            user_id=user_id,
            conversation_id=active_conv_id,
            prompt=cleaned_send,
            settings=settings,
            selected_doc_ids=selected_doc_ids,
            coding_mode=coding_mode,
            use_web_research=use_web,
            image_gen_mode=image_gen_mode,
            attached_image_state=att_now,
        )
        st.rerun()


def main() -> None:
    runtime = bootstrap_runtime()
    if not runtime["database_ready"]:
        inject_aivora_styles("dark")
        render_brand_header()
        st.error(f"Database unavailable ({runtime['storage_backend']}): {runtime['database_error']}")
        return

    current_user = ensure_active_user(use_cookies=True)
    user_id = int(current_user["id"])

    with SessionLocal() as db:
        settings = get_or_create_settings(db, user_id)

    inject_aivora_styles(settings["theme"])

    def _on_model_change(new_model: str) -> None:
        with SessionLocal() as db:
            update_settings(db, user_id, preferred_model=new_model)

    render_sidebar(
        runtime=runtime,
        current_user=current_user,
        settings=settings,
        on_probe_gemini=probe_gemini_connection,
        on_model_change=_on_model_change,
    )

    flash_msg = st.session_state.pop("flash_success", None)
    if flash_msg:
        st.success(flash_msg)

    view = st.session_state.get("active_view", "chat")
    if view == "docs":
        render_documents_panel(current_user, settings)
    elif view == "account":
        render_account_panel(current_user)
    elif view == "memory":
        render_memory_panel(current_user, settings)
    elif view == "settings":
        probe = st.session_state.get("gemini_probe") or {}
        avail = [
            (item.get("id") if isinstance(item, dict) else getattr(item, "id", str(item)))
            for item in (probe.get("installed_models") or [])
        ]
        render_settings_panel(current_user, settings, [a for a in avail if a], probe_gemini_connection)
    else:
        _render_chat_workspace(current_user, settings)


if __name__ == "__main__":
    main()
