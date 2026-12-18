"""Sidebar navigation, conversation manager, model selector, and Gemini health widget."""

from __future__ import annotations

from typing import Any, Callable

import streamlit as st

from app.database.session import SessionLocal
from services.store import delete_conversation, list_conversations, update_conversation
from ui.styles import render_brand_header


def render_sidebar(
    *,
    runtime: dict[str, Any],
    current_user: dict[str, Any],
    settings: dict[str, Any],
    on_probe_gemini: Callable[[str, bool], dict[str, Any]],
    on_model_change: Callable[[str], None],
) -> None:
    user_id = int(current_user["id"])

    with st.sidebar:
        render_brand_header()

        col_new, col_acc = st.columns([2, 1])
        with col_new:
            if st.button("+ New Chat", key="nav_new_chat", use_container_width=True, type="primary"):
                st.session_state["active_view"] = "chat"
                st.session_state["active_conv_id"] = None
                st.session_state["editing_msg_id"] = None
                st.rerun()
        with col_acc:
            acc_label = "Guest" if current_user.get("is_guest") else current_user.get("username", "User")[:10]
            if st.button(acc_label, key="nav_open_account", use_container_width=True):
                st.session_state["active_view"] = "account"
                st.rerun()

        # Primary view navigation
        nav_cols = st.columns(4)
        views = [("chat", "Chat"), ("docs", "Docs"), ("memory", "Memory"), ("settings", "Settings")]
        for idx, (v_key, v_label) in enumerate(views):
            is_cur = st.session_state.get("active_view", "chat") == v_key
            if nav_cols[idx].button(
                v_label,
                key=f"nav_tab_{v_key}",
                type="primary" if is_cur else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = v_key
                st.rerun()

        st.divider()

        # Search + Recent/Saved filter
        search_q = st.text_input(
            "Search conversations",
            key="conv_search_query",
            placeholder="Search conversations...",
            label_visibility="collapsed",
        )
        saved_tab = st.radio(
            "Conversation Filter",
            options=["Recent", "Saved"],
            horizontal=True,
            key="conv_filter_mode",
            label_visibility="collapsed",
        )
        saved_only = saved_tab == "Saved"

        with SessionLocal() as db:
            conv_page = list_conversations(
                db,
                user_id,
                search=search_q,
                saved_only=saved_only,
                page=1,
                page_size=30,
            )

        convs = conv_page["items"]
        st.caption(f"{'Saved' if saved_only else 'Recent'} Conversations ({conv_page['total']})")

        if not convs:
            st.caption("No conversations yet.")
        else:
            active_id = st.session_state.get("active_conv_id")
            for conv in convs:
                cid = conv["id"]
                is_active = cid == active_id and st.session_state.get("active_view", "chat") == "chat"
                title = (conv["title"] or "New Conversation")[:30]
                c_btn, c_save, c_del = st.columns([6, 1.5, 1.5])
                if c_btn.button(
                    f"{'▶ ' if is_active else ''}{title}",
                    key=f"conv_sel_{cid}",
                    use_container_width=True,
                    type="primary" if is_active else "secondary",
                ):
                    st.session_state["active_view"] = "chat"
                    st.session_state["active_conv_id"] = cid
                    st.session_state["editing_msg_id"] = None
                    st.rerun()
                save_icon = "★" if conv["is_saved"] else "☆"
                if c_save.button(save_icon, key=f"conv_save_{cid}", help="Save / Unsave conversation"):
                    with SessionLocal() as db:
                        update_conversation(db, user_id, cid, is_saved=not conv["is_saved"])
                    st.rerun()
                if c_del.button("✕", key=f"conv_del_{cid}", help="Delete conversation"):
                    with SessionLocal() as db:
                        delete_conversation(db, user_id, cid)
                    if st.session_state.get("active_conv_id") == cid:
                        st.session_state["active_conv_id"] = None
                    st.rerun()

        st.divider()

        # Gemini status + Model selector + Retry button
        probe = st.session_state.get("gemini_probe")
        if probe is None:
            probe = on_probe_gemini(settings["preferred_model"], False)
            st.session_state["gemini_probe"] = probe

        available_models = [settings["preferred_model"], "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]
        for item in probe.get("installed_models") or []:
            mid = item.get("id") if isinstance(item, dict) else getattr(item, "id", str(item))
            if mid and mid not in available_models:
                available_models.append(mid)
        dedup_models = list(dict.fromkeys(m for m in available_models if m))

        selected_model = st.selectbox(
            "Gemini Model",
            options=dedup_models,
            index=dedup_models.index(settings["preferred_model"]),
            key="sidebar_model_select",
        )
        if selected_model != settings["preferred_model"]:
            on_model_change(selected_model)
            st.session_state["gemini_probe"] = on_probe_gemini(selected_model, True)
            st.rerun()

        color = probe.get("status_color", "red")
        msg = probe.get("message") or ""
        if color == "green":
            st.success(f"Gemini Ready • {selected_model}")
        elif color == "yellow":
            st.warning(f"Gemini Starting • {msg}")
        else:
            st.error(f"Gemini Unavailable • {msg}")
            instructions = probe.get("instructions") or []
            if instructions:
                with st.expander("Connection Instructions"):
                    for step in instructions:
                        st.caption(f"• {step}")

        if st.button("Retry Gemini Connection", key="sidebar_retry_gemini", use_container_width=True):
            st.session_state["gemini_probe"] = on_probe_gemini(selected_model, True)
            st.rerun()

        cf_id_ok = runtime.get("cloudflare_account_id_configured", runtime.get("cloudflare_configured", False))
        cf_tok_ok = runtime.get("cloudflare_api_token_configured", runtime.get("cloudflare_configured", False))
        if cf_id_ok and cf_tok_ok:
            st.caption("Cloudflare Images: Ready")
        else:
            st.caption(
                f"Cloudflare Images: Not Configured "
                f"(ID: {'OK' if cf_id_ok else 'Missing'}, Token: {'OK' if cf_tok_ok else 'Missing'})"
            )

        db_label = "PostgreSQL" if runtime["storage_backend"] == "postgresql" else "SQLite"
        obj_mode = runtime.get("object_storage_mode", "sqlite_blob")
        obj_labels = {
            "supabase_storage+db": "Supabase Storage",
            "postgresql_bytea": "PostgreSQL BYTEA",
            "sqlite_blob": "SQLite BLOB (Local)",
        }
        obj_label = obj_labels.get(obj_mode, obj_mode)
        st.caption(f"DB: {db_label} • Files: {obj_label} • Embeddings: {runtime['embedding_mode']}")
