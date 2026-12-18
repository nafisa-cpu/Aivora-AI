"""Workspace panels for Account/Auth, Long-Term Memory CRUD, and User Settings."""

from __future__ import annotations

from typing import Any, Callable

import streamlit as st

from app.database.session import SessionLocal
from core.bootstrap import bootstrap_runtime, ensure_cloudflare_credentials_loaded
from core.session_auth import (
    AuthServiceError,
    delete_account,
    login_account,
    provision_guest_session,
    register_account,
    revoke_session_token,
    set_session_auth,
    update_profile,
)
from services.multimodal_service import (
    analyze_user_document,
    compare_user_documents,
    delete_user_document,
    list_user_documents,
    upload_user_document,
)
from services.store import (
    add_memory,
    clear_all_conversations,
    delete_memory,
    list_memories,
    update_memory,
    update_settings,
)


def render_documents_panel(current_user: dict[str, Any], settings: dict[str, Any]) -> None:
    user_id = int(current_user["id"])
    st.subheader("Document Intelligence & RAG")
    st.caption(
        "Upload PDF, DOCX, PPTX, or TXT files. Selected documents ground AIVORA's answers with page citations and can be summarized, explained, compared, or converted to PDF/PPTX."
    )

    uploaded_files = st.file_uploader(
        "Upload Documents (PDF, DOCX, PPTX, TXT)",
        type=["pdf", "docx", "pptx", "txt"],
        accept_multiple_files=True,
        key="docs_panel_uploader",
    )
    if uploaded_files:
        processed_hashes = st.session_state.setdefault("_processed_doc_uploads", set())
        new_count = 0
        for uf in uploaded_files:
            raw = uf.getvalue()
            sig = f"{user_id}:{uf.name}:{len(raw)}:{hash(raw[:2048])}"
            if sig in processed_hashes:
                continue
            try:
                with SessionLocal() as db:
                    doc = upload_user_document(db, user_id, uf.name, raw)
                processed_hashes.add(sig)
                selected = list(st.session_state.get("selected_doc_ids") or [])
                if doc["id"] not in selected:
                    selected.append(doc["id"])
                    st.session_state["selected_doc_ids"] = selected
                new_count += 1
            except Exception as exc:
                st.error(f"Upload failed for {uf.name}: {getattr(exc, 'detail', str(exc))}")
        if new_count > 0:
            st.session_state["flash_success"] = f"Indexed {new_count} document(s) for RAG."
            st.rerun()

    with SessionLocal() as db:
        docs = list_user_documents(db, user_id)

    if not docs:
        st.info("No uploaded documents yet. Upload a PDF, DOCX, PPTX, or TXT above.")
        return

    selected_ids = list(st.session_state.get("selected_doc_ids") or [])
    valid_ids = {d["id"] for d in docs}
    selected_ids = [did for did in selected_ids if did in valid_ids]

    st.markdown("#### Uploaded Files (Check to include in RAG Chat)")
    for d in docs:
        did = d["id"]
        with st.container(border=True):
            c_chk, c_info, c_del = st.columns([0.8, 6.2, 1.2])
            checked = c_chk.checkbox("Use", value=did in selected_ids, key=f"doc_chk_{did}", label_visibility="collapsed")
            if checked and did not in selected_ids:
                selected_ids.append(did)
            elif not checked and did in selected_ids:
                selected_ids.remove(did)
            pages_str = f"{d['page_count']} pages" if d["page_count"] else "document"
            c_info.markdown(
                f"**{d['filename']}** (`{d['file_type'].upper()}` • {pages_str} • {d['chunk_count']} chunks • {round(d['file_size']/1024, 1)} KB)"
            )
            if c_del.button("Delete", key=f"doc_del_{did}", use_container_width=True):
                with SessionLocal() as db:
                    delete_user_document(db, user_id, did)
                if did in selected_ids:
                    selected_ids.remove(did)
                st.session_state["selected_doc_ids"] = selected_ids
                st.rerun()

    st.session_state["selected_doc_ids"] = selected_ids

    st.divider()
    st.markdown("#### Document Analysis Tools")
    doc_labels = {d["id"]: d["filename"] for d in docs}
    target_id = st.selectbox(
        "Target Document",
        options=[d["id"] for d in docs],
        format_func=lambda x: doc_labels.get(x, str(x)),
        key="doc_tool_target",
    )
    para_input = st.text_area(
        "Optional Paragraph to Explain",
        placeholder="Paste a difficult paragraph from this document to explain...",
        key="doc_explain_para",
    )

    tc1, tc2, tc3 = st.columns(3)
    if tc1.button("Summarize Document", key="btn_doc_sum", use_container_width=True):
        with st.spinner("Summarizing document..."):
            try:
                with SessionLocal() as db:
                    st.session_state["doc_analysis_res"] = analyze_user_document(
                        db,
                        user_id=user_id,
                        document_id=int(target_id),
                        mode="summarize",
                        model_name=settings["preferred_model"],
                    )
            except Exception as exc:
                st.error(str(exc))

    if tc2.button("Extract Key Points", key="btn_doc_pts", use_container_width=True):
        with st.spinner("Extracting key points..."):
            try:
                with SessionLocal() as db:
                    st.session_state["doc_analysis_res"] = analyze_user_document(
                        db,
                        user_id=user_id,
                        document_id=int(target_id),
                        mode="key_points",
                        model_name=settings["preferred_model"],
                    )
            except Exception as exc:
                st.error(str(exc))

    if tc3.button("Explain Paragraph", key="btn_doc_exp", use_container_width=True):
        with st.spinner("Explaining paragraph..."):
            try:
                with SessionLocal() as db:
                    st.session_state["doc_analysis_res"] = analyze_user_document(
                        db,
                        user_id=user_id,
                        document_id=int(target_id),
                        mode="explain_paragraph",
                        paragraph=para_input,
                        model_name=settings["preferred_model"],
                    )
            except Exception as exc:
                st.error(str(exc))

    if len(docs) >= 2:
        cmp_ids = st.multiselect(
            "Compare Documents (select 2+)",
            options=[d["id"] for d in docs],
            default=[d["id"] for d in docs[:2]],
            format_func=lambda x: doc_labels.get(x, str(x)),
            key="doc_compare_sel",
        )
        if st.button("Compare Selected Documents", key="btn_doc_cmp", disabled=len(cmp_ids) < 2):
            with st.spinner("Comparing documents..."):
                try:
                    with SessionLocal() as db:
                        st.session_state["doc_analysis_res"] = compare_user_documents(
                            db,
                            user_id=user_id,
                            document_ids=[int(x) for x in cmp_ids],
                            model_name=settings["preferred_model"],
                        )
                except Exception as exc:
                    st.error(str(exc))

    analysis = st.session_state.get("doc_analysis_res")
    if isinstance(analysis, dict) and analysis.get("answer"):
        with st.container(border=True):
            st.markdown(analysis["answer"])
            cits = analysis.get("citations") or []
            if cits:
                with st.expander(f"Citations ({len(cits)})"):
                    for c in cits:
                        pg = f" — Page {c['page_number']}" if c.get("page_number") else ""
                        st.markdown(f"**{c['filename']}{pg}**")
                        st.caption(c.get("excerpt", ""))


def render_account_panel(current_user: dict[str, Any]) -> None:
    st.subheader("Account & Session Isolation")
    st.caption(
        "Each account maintains isolated conversations, memories, uploaded documents, and generated files."
    )

    is_guest = bool(current_user.get("is_guest"))
    st.info(
        f"Active Session: **{current_user.get('full_name')}** "
        f"(`{current_user.get('username')}` • {'Guest Session' if is_guest else current_user.get('email')})"
    )

    tab_login, tab_reg, tab_profile = st.tabs(["Sign In", "Create Account", "Profile & Sign Out"])

    with tab_login:
        with st.form("login_form"):
            ident = st.text_input("Username or Email")
            pwd = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign In", type="primary")
        if submitted:
            try:
                with SessionLocal() as db:
                    tok, user_dict = login_account(db, identifier=ident, password=pwd)
                set_session_auth(tok, user_dict, sync_cookie=True)
                st.session_state["active_conv_id"] = None
                st.session_state["active_view"] = "chat"
                st.session_state["flash_success"] = f"Welcome back, {user_dict['full_name']}!"
                st.rerun()
            except AuthServiceError as exc:
                st.error(str(exc))

    with tab_reg:
        with st.form("register_form"):
            r_user = st.text_input("Username")
            r_email = st.text_input("Email")
            r_name = st.text_input("Full Name (optional)")
            r_pwd = st.text_input("Password (min 8 characters)", type="password")
            reg_submitted = st.form_submit_button("Create Account", type="primary")
        if reg_submitted:
            try:
                with SessionLocal() as db:
                    tok, user_dict = register_account(
                        db,
                        username=r_user,
                        email=r_email,
                        full_name=r_name,
                        password=r_pwd,
                    )
                set_session_auth(tok, user_dict, sync_cookie=True)
                st.session_state["active_conv_id"] = None
                st.session_state["active_view"] = "chat"
                st.session_state["flash_success"] = f"Account created for {user_dict['username']}!"
                st.rerun()
            except AuthServiceError as exc:
                st.error(str(exc))

    with tab_profile:
        with st.form("profile_update_form"):
            new_name = st.text_input("Display Name", value=current_user.get("full_name", ""))
            save_prof = st.form_submit_button("Save Profile")
        if save_prof:
            try:
                with SessionLocal() as db:
                    updated = update_profile(db, int(current_user["id"]), new_name)
                st.session_state["current_user"] = updated
                st.session_state["flash_success"] = "Profile updated."
                st.rerun()
            except AuthServiceError as exc:
                st.error(str(exc))

        if not is_guest:
            if st.button("Sign Out (Switch to Isolated Guest Session)", key="btn_logout"):
                old_tok = str(st.session_state.get("auth_token") or "")
                with SessionLocal() as db:
                    revoke_session_token(db, old_tok)
                    new_tok, guest_dict = provision_guest_session(db)
                set_session_auth(new_tok, guest_dict, sync_cookie=True)
                st.session_state["active_conv_id"] = None
                st.session_state["active_view"] = "chat"
                st.rerun()


def render_memory_panel(current_user: dict[str, Any], settings: dict[str, Any]) -> None:
    user_id = int(current_user["id"])
    st.subheader("Long-Term AI Memory")
    st.caption(
        "Manage user-approved preferences and facts isolated to your account. "
        "Sensitive personal secrets are never stored automatically."
    )

    if not settings.get("memory_enabled", True):
        st.warning("Long-term memory injection is currently disabled in Settings.")

    with st.form("add_memory_form", clear_on_submit=True):
        c1, c2 = st.columns([1, 3])
        cat = c1.selectbox("Category", options=["preference", "fact", "context", "instruction"])
        content = c2.text_input("Memory Content", placeholder="e.g., Explain complex algorithms with step-by-step Python examples")
        added = st.form_submit_button("Save Memory", type="primary")
    if added:
        try:
            with SessionLocal() as db:
                add_memory(db, user_id, category=cat, content=content, source="user")
            st.session_state["flash_success"] = "Memory saved."
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))

    with SessionLocal() as db:
        items = list_memories(db, user_id)

    if not items:
        st.info("No saved memories yet.")
        return

    for mem in items:
        mid = mem["id"]
        with st.container(border=True):
            cols = st.columns([1.2, 5.5, 1.3, 1.0])
            new_cat = cols[0].selectbox(
                "Cat",
                options=["preference", "fact", "context", "instruction"],
                index=["preference", "fact", "context", "instruction"].index(mem["category"])
                if mem["category"] in ("preference", "fact", "context", "instruction")
                else 0,
                key=f"mem_cat_{mid}",
                label_visibility="collapsed",
            )
            new_txt = cols[1].text_input(
                "Content",
                value=mem["content"],
                key=f"mem_txt_{mid}",
                label_visibility="collapsed",
            )
            if cols[2].button("Update", key=f"mem_upd_{mid}", use_container_width=True):
                try:
                    with SessionLocal() as db:
                        update_memory(db, user_id, mid, category=new_cat, content=new_txt)
                    st.session_state["flash_success"] = "Memory updated."
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
            if cols[3].button("Delete", key=f"mem_del_{mid}", use_container_width=True):
                with SessionLocal() as db:
                    delete_memory(db, user_id, mid)
                st.rerun()


def render_settings_panel(
    current_user: dict[str, Any],
    settings: dict[str, Any],
    available_models: list[str],
    on_probe_gemini: Callable[[str, bool], dict[str, Any]],
) -> None:
    user_id = int(current_user["id"])
    st.subheader("AIVORA Settings")

    lang_options = ["auto", "en", "hi", "kn", "es", "fr", "de"]
    style_options = ["balanced", "concise", "detailed", "technical"]
    model_options = list(dict.fromkeys([settings["preferred_model"], *available_models, "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]))

    with st.form("settings_form"):
        c1, c2 = st.columns(2)
        theme = c1.selectbox("Theme", options=["dark", "light"], index=0 if settings["theme"] == "dark" else 1)
        lang = c2.selectbox(
            "Preferred Response Language",
            options=lang_options,
            index=lang_options.index(settings["language"]) if settings["language"] in lang_options else 0,
        )

        c3, c4 = st.columns(2)
        pref_model = c3.selectbox(
            "Default Gemini Model",
            options=model_options,
            index=model_options.index(settings["preferred_model"]),
        )
        style = c4.selectbox(
            "Response Style",
            options=style_options,
            index=style_options.index(settings["response_style"]) if settings["response_style"] in style_options else 0,
        )

        mem_enabled = st.checkbox("Enable Long-Term Memory Injection", value=settings["memory_enabled"])
        c5, c6 = st.columns(2)
        auto_speak = c5.checkbox("Auto-speak Voice Responses (Stage 3)", value=settings["voice_auto_speak"])
        voice_rate = c6.slider("Voice Rate", min_value=0.5, max_value=2.0, step=0.1, value=float(settings["voice_rate"]))

        save_btn = st.form_submit_button("Save Settings", type="primary")

    if save_btn:
        with SessionLocal() as db:
            update_settings(
                db,
                user_id,
                theme=theme,
                language=lang,
                preferred_model=pref_model,
                response_style=style,
                memory_enabled=mem_enabled,
                voice_auto_speak=auto_speak,
                voice_rate=voice_rate,
            )
        st.session_state["gemini_probe"] = on_probe_gemini(pref_model, False)
        st.session_state["flash_success"] = "Settings saved."
        st.rerun()

    st.divider()
    with st.expander("Credential & Environment Diagnostics", expanded=False):
        diag = ensure_cloudflare_credentials_loaded()
        st.caption(
            f"Secrets Source: `{diag['secrets_source']}` • "
            f"GEMINI_API_KEY: **{'Configured' if diag['gemini_api_key_configured'] else 'Missing'}** • "
            f"CLOUDFLARE_ACCOUNT_ID: **{'Configured' if diag['cloudflare_account_id_configured'] else 'Missing'}** • "
            f"CLOUDFLARE_API_TOKEN: **{'Configured' if diag['cloudflare_api_token_configured'] else 'Missing'}** • "
            f"PostgreSQL URL: **{'Configured' if diag['database_url_configured'] else 'SQLite Fallback'}**"
        )
        if st.button("Reload Streamlit Secrets", key="btn_reload_secrets"):
            bootstrap_runtime(force_reload=True)
            st.session_state["flash_success"] = "Reloaded runtime configuration from Secrets/environment."
            st.rerun()

    st.divider()
    st.markdown("#### Danger Zone")
    col_clr, col_del = st.columns(2)

    with col_clr:
        confirm_clear = st.checkbox("Confirm clearing all my conversations", key="confirm_clear_history")
        if st.button("Clear Conversation History", key="btn_clear_history", disabled=not confirm_clear):
            with SessionLocal() as db:
                deleted = clear_all_conversations(db, user_id)
            st.session_state["active_conv_id"] = None
            st.session_state["flash_success"] = f"Cleared {deleted} conversation(s)."
            st.rerun()

    with col_del:
        is_guest = bool(current_user.get("is_guest"))
        del_pwd = "" if is_guest else st.text_input("Confirm Password to Delete Account", type="password", key="del_acct_pwd")
        confirm_del = st.checkbox("Permanently delete this account & all data", key="confirm_del_account")
        if st.button("Delete Account", key="btn_delete_account", disabled=not confirm_del):
            try:
                old_tok = str(st.session_state.get("auth_token") or "")
                with SessionLocal() as db:
                    revoke_session_token(db, old_tok)
                    delete_account(db, user_id, password=del_pwd)
                    new_tok, guest_dict = provision_guest_session(db)
                set_session_auth(new_tok, guest_dict, sync_cookie=True)
                st.session_state["active_conv_id"] = None
                st.session_state["active_view"] = "chat"
                st.session_state["flash_success"] = "Account deleted cleanly; started fresh guest session."
                st.rerun()
            except AuthServiceError as exc:
                st.error(str(exc))
