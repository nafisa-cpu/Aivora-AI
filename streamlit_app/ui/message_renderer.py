"""Rich Streamlit message renderer for Markdown, Mermaid flowcharts, Sandbox Python, Images, PDFs/PPTX, and Citations."""

from __future__ import annotations

import re
from typing import Any

import streamlit as st

from app.database.session import SessionLocal
from app.security.code_sandbox import run_python_sandboxed
from services.multimodal_service import (
    get_user_generated_file_bytes,
    get_user_image_bytes,
    render_pdf_preview_pngs,
)
from ui.mermaid_component import render_mermaid_diagram, split_markdown_and_mermaid

_PYTHON_BLOCK_RE = re.compile(r"```python\s*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)


def render_assistant_content_rich(
    content: str,
    *,
    theme: str = "dark",
    msg_key: str = "0",
) -> None:
    """Render Markdown + visual Mermaid flowcharts + sandbox runner for Python code blocks."""
    segments = split_markdown_and_mermaid(content)
    for seg_idx, (kind, body) in enumerate(segments):
        if kind == "mermaid":
            render_mermaid_diagram(body, theme=theme, key_suffix=f"{msg_key}_{seg_idx}")
        else:
            st.markdown(body)

    # Optional isolated Python sandbox execution buttons on Python code snippets
    py_blocks = [m.group(1).strip() for m in _PYTHON_BLOCK_RE.finditer(content or "") if m.group(1).strip()]
    for b_idx, code_src in enumerate(py_blocks[:2]):
        sandbox_key = f"sandbox_out_{msg_key}_{b_idx}"
        if st.button(f"Run Python Snippet #{b_idx + 1} in Isolated Sandbox", key=f"run_py_{msg_key}_{b_idx}"):
            st.session_state[sandbox_key] = run_python_sandboxed(code_src)
        if sandbox_key in st.session_state:
            res = st.session_state[sandbox_key]
            with st.container(border=True):
                st.caption("Isolated Python Sandbox Output" if res.get("ok") else "Sandbox Execution Notice")
                if res.get("stdout"):
                    st.code(res["stdout"], language="text")
                if res.get("stderr"):
                    st.error(res["stderr"])


def render_message_attachments(
    *,
    user_id: int,
    msg: dict[str, Any],
) -> None:
    """Render generated/edited images, uploaded images, PDF/PPTX download+preview cards, citations, and web sources."""
    mid = msg["id"]
    meta = msg.get("metadata") or {}

    # 1. Attached user image preview
    if meta.get("uploaded_image_id") and msg["role"] == "user":
        with SessionLocal() as db:
            img_res = get_user_image_bytes(db, user_id, int(meta["uploaded_image_id"]))
        if img_res is not None:
            raw_b, _mime, fname = img_res
            st.image(raw_b, caption=fname, width=280)

    # 2. Generated / Edited image from Cloudflare Workers AI
    if meta.get("image_id") and msg["role"] == "assistant":
        img_id = int(meta["image_id"])
        with SessionLocal() as db:
            img_res = get_user_image_bytes(db, user_id, img_id)
        if img_res is not None:
            raw_b, mime, fname = img_res
            st.image(raw_b, caption=f"{meta.get('image_model', 'Cloudflare FLUX')} • {fname}", width=480)
            ic1, ic2, _ = st.columns([1.6, 1.6, 4])
            ic1.download_button(
                "Download Image",
                data=raw_b,
                file_name=fname or f"aivora-image-{img_id}.jpg",
                mime=mime or "image/jpeg",
                key=f"dl_img_{mid}_{img_id}",
            )
            if ic2.button("Edit This Image", key=f"edit_img_btn_{mid}_{img_id}"):
                st.session_state["attached_image_state"] = {
                    "image_id": img_id,
                    "filename": fname,
                    "mime_type": mime,
                    "is_edit_ref": True,
                }
                st.rerun()

    # 3. Generated PDF / PPTX file card
    gen_file = meta.get("generated_file")
    if isinstance(gen_file, dict) and gen_file.get("file_id"):
        fid = int(gen_file["file_id"])
        fmt = str(gen_file.get("file_format") or "pdf").lower()
        count_txt = (
            f"{gen_file.get('slide_count', 0)} slides"
            if fmt == "pptx"
            else f"{gen_file.get('page_count', 0)} pages"
        )
        kb = round((gen_file.get("file_size") or 0) / 1024, 1)
        with st.container(border=True):
            st.markdown(f"**{gen_file.get('filename', 'document')}** (`{fmt.upper()}` • {count_txt} • {kb} KB)")
            with SessionLocal() as db:
                file_tuple = get_user_generated_file_bytes(db, user_id, fid)
            if file_tuple is not None:
                fbytes, fname, fmime = file_tuple
                fc1, fc2, _ = st.columns([1.8, 1.8, 4])
                fc1.download_button(
                    f"Download {fmt.upper()}",
                    data=fbytes,
                    file_name=fname,
                    mime=fmime,
                    key=f"dl_file_{mid}_{fid}",
                )
                if fmt == "pdf":
                    prev_key = f"preview_pdf_{mid}_{fid}"
                    if fc2.button("Toggle PDF Preview", key=f"btn_prev_{mid}_{fid}"):
                        st.session_state[prev_key] = not st.session_state.get(prev_key, False)
                    if st.session_state.get(prev_key):
                        pages = render_pdf_preview_pngs(fbytes, max_pages=3)
                        if pages:
                            pcols = st.columns(len(pages))
                            for idx, pbytes in enumerate(pages):
                                pcols[idx].image(pbytes, caption=f"Page {idx + 1}", use_container_width=True)
            else:
                st.warning("Generated file is no longer present on disk (ephemeral storage reset). Ask AIVORA to create a new version.")

    is_local_turn = isinstance(meta.get("local_places"), dict)

    # 4. Document Citations (RAG) — never shown on local-place recommendation turns
    citations = [] if is_local_turn else (meta.get("citations") or [])
    if citations:
        with st.expander(f"Document Citations ({len(citations)})"):
            for cit in citations:
                pg = f" — Page {cit['page_number']}" if cit.get("page_number") else ""
                st.markdown(f"**{cit.get('filename', 'Document')}{pg}**")
                if cit.get("excerpt"):
                    st.caption(cit["excerpt"])

    # 5. Retrieved Web Sources (separate section)
    web_sources = meta.get("web_sources") or []
    web_notice = meta.get("web_notice") or ""
    if web_sources:
        with st.expander(f"Retrieved Web Sources ({len(web_sources)})"):
            for src in web_sources:
                title = src.get("title") or src.get("url") or "Source"
                url = str(src.get("url") or "").strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")
                if url.startswith(("http://", "https://")):
                    st.markdown(f"- [{title}]({url})")
                else:
                    st.markdown(f"- {title}")
                if src.get("snippet"):
                    st.caption(src["snippet"])
    elif web_notice:
        st.caption(f"Web research note: {web_notice}")

    # 6. Verified Place Map & Official Links (separate section)
    local_places = meta.get("local_places")
    if isinstance(local_places, dict) and not local_places.get("awaiting_location"):
        places_list = local_places.get("places") or []
        with st.expander(f"Verified Place Map & Official Links ({len(places_list)})"):
            if not places_list:
                st.caption("No structured business entries were extracted directly; see Retrieved Web Sources above for verified links.")
            for pl in places_list:
                name = pl.get("name") or "Place"
                addr = pl.get("address") or "Unavailable"
                rating = pl.get("rating") or "Not verified"
                rev = pl.get("review_count") or "Not verified"
                price = pl.get("price") or "Unavailable"
                hours = pl.get("opening_hours") or "Not verified"
                src_type = pl.get("source_type") or "Live Search"

                maps_u = str(pl.get("maps_url") or "").strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")
                web_u = str(pl.get("website_url") or pl.get("source_url") or "").strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")

                links_md = []
                if maps_u.startswith(("http://", "https://")):
                    links_md.append(f"[Google Maps]({maps_u})")
                if web_u.startswith(("http://", "https://")):
                    links_md.append(f"[Source / Official Link]({web_u})")
                link_str = " • ".join(links_md) if links_md else "No external link available"
                st.markdown(f"**{name}** ({src_type}) — {link_str}")
                st.caption(
                    f"Address: {addr} | Rating: {rating} (Reviews: {rev}) | Price: {price} | Hours: {hours}"
                )
