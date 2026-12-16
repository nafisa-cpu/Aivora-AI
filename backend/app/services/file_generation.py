import asyncio
from datetime import datetime, timezone
import inspect
import io
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape as xml_escape

import pymupdf
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt
from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy.orm import Session

from app.ai.base_provider import ProviderError
from app.ai.provider_manager import get_active_provider, get_effective_default_model
from app.config import get_settings
from app.models.entities import (
    Conversation,
    DocumentChunk,
    GeneratedFile,
    Message,
    UploadedDocument,
    User,
)
from app.security.guards import (
    safe_user_storage_dir,
    sanitize_filename,
    sanitize_untrusted_context,
)

logger = logging.getLogger("aivora.files")

PDF_MIME = "application/pdf"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


class FileGenerationError(Exception):
    """Structured user-safe file generation error with HTTP status code."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _safe_xml_text(text: Any) -> str:
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(text or ""))
    return xml_escape(cleaned)


def _slug_filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", (title or "aivora-document").lower()).strip("-")
    slug = slug[:48] or "aivora-document"
    return sanitize_filename(f"{slug}.{ext}")


def _extract_json_object(raw_text: str) -> dict:
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise ValueError("Empty response from AI model.")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    obj = json.loads(cleaned)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object.")
    return obj


def _map_provider_error(exc: ProviderError) -> FileGenerationError:
    msg = str(exc)
    lowered = msg.lower()
    if "rate" in lowered or "429" in lowered or "quota" in lowered:
        return FileGenerationError(msg, status_code=429)
    if "key" in lowered or "auth" in lowered:
        return FileGenerationError(msg, status_code=503)
    return FileGenerationError(msg, status_code=503)


def _collect_source_context(
    *,
    db: Session,
    user_id: int,
    document_ids: list[int],
    inline_sources: list[dict[str, Any]],
) -> tuple[list[str], str]:
    source_names: list[str] = []
    excerpts: list[str] = []

    if document_ids:
        docs = (
            db.query(UploadedDocument)
            .filter(
                UploadedDocument.id.in_(document_ids),
                UploadedDocument.user_id == user_id,
            )
            .all()
        )
        found_ids = {d.id for d in docs}
        missing = [did for did in document_ids if did not in found_ids]
        if missing:
            raise FileGenerationError(
                "One or more selected source documents could not be found or belong to another user.",
                status_code=404,
            )
        doc_map = {d.id: d for d in docs}
        for d in docs:
            if d.filename not in source_names:
                source_names.append(d.filename)
        chunks = (
            db.query(DocumentChunk)
            .filter(
                DocumentChunk.document_id.in_(list(found_ids)),
                DocumentChunk.user_id == user_id,
            )
            .order_by(DocumentChunk.document_id.asc(), DocumentChunk.chunk_index.asc())
            .limit(45)
            .all()
        )
        for ch in chunks:
            fname = doc_map[ch.document_id].filename if ch.document_id in doc_map else "Document"
            pg = f" (p.{ch.page_number})" if ch.page_number else ""
            excerpts.append(f"[{fname}{pg}] {sanitize_untrusted_context(ch.content, 1100)}")

    if inline_sources:
        for idx, item in enumerate(inline_sources[:40]):
            if not isinstance(item, dict) or not item.get("content"):
                continue
            fname = str(item.get("filename") or f"Source {idx + 1}")[:120]
            if fname not in source_names:
                source_names.append(fname)
            pg = f" (p.{item.get('page_number')})" if item.get("page_number") else ""
            excerpts.append(
                f"[{fname}{pg}] {sanitize_untrusted_context(str(item['content']), 1100)}"
            )

    combined = "\n\n".join(excerpts)[:18000]
    return source_names, combined


def _extract_outline_from_existing_file(row: GeneratedFile) -> dict[str, Any]:
    """Reconstruct outline metadata from an owned GeneratedFile when context_json is absent."""
    chapters: list[dict[str, str]] = []
    p = Path(row.stored_path) if row.stored_path else None
    if p and p.exists():
        try:
            if row.file_format == "pdf":
                with pymupdf.open(str(p)) as doc:
                    for idx, page in enumerate(doc):
                        if idx >= 35:
                            break
                        lines = [ln.strip() for ln in (page.get_text("text") or "").splitlines() if ln.strip()]
                        lines = [ln for ln in lines if not ln.startswith("Think Beyond. Ask Aivora.") and not ln.startswith("Page ")]
                        if lines:
                            chapters.append({"heading": lines[0][:120], "subheading": (lines[1][:120] if len(lines) > 1 else "")})
            elif row.file_format == "pptx":
                prs = Presentation(str(p))
                for idx, slide in enumerate(prs.slides):
                    if idx >= 30:
                        break
                    title_txt = ""
                    if slide.shapes.title and slide.shapes.title.text:
                        title_txt = slide.shapes.title.text.strip()
                    if title_txt:
                        chapters.append({"heading": title_txt[:120], "subheading": ""})
        except Exception:
            pass
    return {
        "file_id": row.id,
        "conversation_id": row.conversation_id,
        "owner_user_id": row.user_id,
        "file_format": row.file_format,
        "title": row.title or row.filename,
        "topic": row.title or row.filename,
        "page_count": row.page_count,
        "slide_count": row.slide_count,
        "chapters_summary": chapters,
    }


def _build_context_from_row(
    row: GeneratedFile,
    fallback_context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if isinstance(row.context_json, dict) and (row.context_json.get("topic") or row.context_json.get("title")):
        ctx = dict(row.context_json)
    else:
        ctx = _extract_outline_from_existing_file(row)
        if isinstance(fallback_context, dict):
            if fallback_context.get("topic"):
                ctx["topic"] = fallback_context["topic"]
            if fallback_context.get("original_request"):
                ctx["original_request"] = fallback_context["original_request"]
    ctx["file_id"] = row.id
    ctx["conversation_id"] = row.conversation_id
    ctx["owner_user_id"] = row.user_id
    ctx["title"] = ctx.get("title") or row.title
    ctx["page_count"] = ctx.get("page_count") or row.page_count
    ctx["slide_count"] = ctx.get("slide_count") or row.slide_count
    return ctx


def _resolve_or_create_conversation(
    *,
    db: Session,
    user_id: int,
    conversation_id: Optional[int],
    title_hint: str,
) -> int:
    if conversation_id is not None:
        owned_conv = (
            db.query(Conversation)
            .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
            .first()
        )
        if owned_conv is not None:
            return owned_conv.id
    new_conv = Conversation(
        user_id=user_id,
        title=(title_hint or "New Document").strip()[:200] or "New Document",
    )
    db.add(new_conv)
    db.flush()
    return new_conv.id


def _resolve_previous_document_context(
    *,
    db: Session,
    user_id: int,
    previous_file_id: Optional[int],
    previous_context: Optional[dict[str, Any]],
    conversation_id: Optional[int] = None,
    file_format: str = "pdf",
    is_revision: bool = False,
) -> tuple[Optional[dict[str, Any]], Optional[int]]:
    any_row = (
        db.query(GeneratedFile).filter(GeneratedFile.id == previous_file_id).first()
        if previous_file_id is not None
        else None
    )
    has_inline = bool(
        isinstance(previous_context, dict) and (previous_context.get("topic") or previous_context.get("title"))
    )
    logger.info(
        "File revision resolution: auth_user=%s conversation_id=%s prev_file_id=%s record_exists=%s file_owner=%s owner_matches=%s has_inline_context=%s",
        user_id,
        conversation_id,
        previous_file_id,
        any_row is not None,
        any_row.user_id if any_row is not None else None,
        bool(any_row is not None and any_row.user_id == user_id),
        has_inline,
    )

    # 1. Explicit previous_file_id (strictly enforces owner isolation)
    if previous_file_id is not None:
        if any_row is not None and any_row.user_id != user_id:
            raise FileGenerationError(
                "Previous generated document was not found or belongs to another account.",
                status_code=404,
            )
        if any_row is not None and any_row.user_id == user_id:
            return _build_context_from_row(any_row, previous_context), any_row.id

    # Verify conversation ownership before falling back to conversation-scoped records
    owned_conv_id: Optional[int] = None
    if conversation_id is not None:
        owned_conv = (
            db.query(Conversation)
            .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
            .first()
        )
        if owned_conv is not None:
            owned_conv_id = owned_conv.id

    # 2. Latest assistant message referencing a generated file in the same owned conversation
    if owned_conv_id is not None and (is_revision or previous_file_id is not None):
        recent_msgs = (
            db.query(Message)
            .filter(
                Message.conversation_id == owned_conv_id,
                Message.user_id == user_id,
                Message.role == "assistant",
            )
            .order_by(Message.id.desc())
            .limit(25)
            .all()
        )
        for msg in recent_msgs:
            meta = msg.metadata_json if isinstance(msg.metadata_json, dict) else {}
            gf = meta.get("generated_file") if isinstance(meta.get("generated_file"), dict) else {}
            dc = meta.get("document_context") if isinstance(meta.get("document_context"), dict) else {}
            cand_id = gf.get("file_id") or dc.get("file_id")
            if isinstance(cand_id, int):
                msg_row = (
                    db.query(GeneratedFile)
                    .filter(
                        GeneratedFile.id == cand_id,
                        GeneratedFile.user_id == user_id,
                        GeneratedFile.file_format == file_format,
                    )
                    .first()
                )
                if msg_row is not None:
                    return _build_context_from_row(msg_row, previous_context), msg_row.id

    # 3. Latest eligible generated file owned by user & linked to the same conversation
    if owned_conv_id is not None and (is_revision or previous_file_id is not None):
        conv_row = (
            db.query(GeneratedFile)
            .filter(
                GeneratedFile.conversation_id == owned_conv_id,
                GeneratedFile.user_id == user_id,
                GeneratedFile.file_format == file_format,
            )
            .order_by(GeneratedFile.id.desc())
            .first()
        )
        if conv_row is not None:
            return _build_context_from_row(conv_row, previous_context), conv_row.id

    if previous_file_id is not None:
        raise FileGenerationError(
            "Previous generated document was not found or belongs to another account.",
            status_code=404,
        )

    if has_inline:
        return dict(previous_context), None
    return None, None


def _build_revision_grounding_prompt(
    *,
    prior_context: Optional[dict[str, Any]],
    follow_up_instructions: Optional[str],
) -> tuple[str, str]:
    """Return (effective_topic, revision_prompt_block) preserving prior subject & outline."""
    if not prior_context:
        return "", ""

    orig_topic = str(prior_context.get("topic") or prior_context.get("original_request") or prior_context.get("title") or "").strip()
    orig_title = str(prior_context.get("title") or orig_topic).strip()
    prior_chapters = prior_context.get("chapters_summary") or prior_context.get("chapters") or []
    outline_lines = []
    for idx, ch in enumerate(prior_chapters[:35], start=1):
        if isinstance(ch, dict):
            h = str(ch.get("heading") or ch.get("title") or f"Section {idx}").strip()
            sub = str(ch.get("subheading") or ch.get("focus") or ch.get("takeaway") or "").strip()
            outline_lines.append(f"{idx}. {h}" + (f" — {sub}" if sub else ""))
        elif isinstance(ch, str) and ch.strip():
            outline_lines.append(f"{idx}. {ch.strip()}")

    block = (
        "\nDOCUMENT REVISION & EXPANSION MODE (MANDATORY):\n"
        f"- Previous Document Title: {orig_title!r}\n"
        f"- Original Topic / Subject: {orig_topic!r}\n"
        f"- User Follow-Up Instructions: {(follow_up_instructions or 'Expand all sections with deeper explanations, examples, diagrams, and tables.')!r}\n"
        "- STRICT RULE: Keep the exact same core subject/domain as the previous document. Do NOT switch to a generic or unrelated topic.\n"
        "- Preserve and expand existing chapters with richer explanations, definitions, concrete real-world examples, comparisons, and requested additions (and add new deep-dive chapters if expanding page/slide count).\n"
    )
    if outline_lines:
        block += "Previous Document Sections to Preserve & Expand:\n" + "\n".join(outline_lines) + "\n"
    return orig_topic, block


async def _call_gemini_json(
    *,
    provider: Any,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: int = 50,
) -> dict:
    extra_kwargs: dict[str, Any] = {}
    try:
        if "timeout_seconds" in inspect.signature(provider.chat_once).parameters:
            extra_kwargs["timeout_seconds"] = timeout_seconds
    except Exception:
        pass

    try:
        raw = await provider.chat_once(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            **extra_kwargs,
        )
    except ProviderError as exc:
        raise _map_provider_error(exc)
    except Exception as exc:
        raise FileGenerationError(f"AI content generation failed: {str(exc)[:180]}", status_code=502)

    try:
        return _extract_json_object(raw)
    except Exception:
        # Retry once with explicit strict JSON reminder
        try:
            raw2 = await provider.chat_once(
                model=model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": user_prompt
                        + "\n\nCRITICAL: Output ONLY valid RFC-8259 JSON with no markdown commentary outside the JSON object.",
                    },
                ],
                **extra_kwargs,
            )
            return _extract_json_object(raw2)
        except ProviderError as exc:
            raise _map_provider_error(exc)
        except Exception as exc:
            raise FileGenerationError(
                f"Gemini returned malformed document structure JSON: {str(exc)[:140]}",
                status_code=502,
            )


def _language_instruction(language: str) -> str:
    lang_map = {
        "en": "English",
        "hi": "Hindi",
        "kn": "Kannada",
        "es": "Spanish",
        "fr": "French",
        "de": "German",
    }
    if not language or language == "auto":
        return "Write in the same language as the user's request (defaulting to clear English if English was used)."
    return f"Write all headings, body paragraphs, tables, labels, and bullets strictly in {lang_map.get(language, language)}."


async def _plan_pdf_content(
    *,
    topic: str,
    target_pages: int,
    language: str,
    detail_level: str,
    include_diagrams: bool,
    include_tables: bool,
    source_names: list[str],
    source_context: str,
    model_override: Optional[str],
    prior_context: Optional[dict[str, Any]] = None,
    follow_up_instructions: Optional[str] = None,
) -> tuple[dict, str]:
    provider = get_active_provider()
    model_name = (model_override or get_effective_default_model()).strip()

    has_toc = target_pages >= 8
    body_count = max(1, target_pages - (2 if has_toc else (1 if target_pages >= 2 else 0)))

    orig_topic, revision_block = _build_revision_grounding_prompt(
        prior_context=prior_context,
        follow_up_instructions=follow_up_instructions,
    )
    effective_topic = orig_topic or topic
    effective_detail = "detailed" if revision_block else detail_level

    source_rule = ""
    if source_context:
        source_rule = (
            f"\nSOURCE DOCUMENT GROUNDING (MANDATORY):\n"
            f"Source files: {', '.join(source_names)}.\n"
            "Base the document accurately on the source content below. Do NOT invent unsupported data or cite external facts not present or clearly implied as context.\n"
            f"---\n{source_context}\n---\n"
        )

    sys_prompt = (
        "You are an expert technical writer, educator, and editorial designer preparing structured content for PDF rendering in AIVORA.\n"
        f"{_language_instruction(language)}\n"
        "Output ONLY valid JSON matching the exact requested schema. Do NOT output PDF code, Python code to build a PDF, or refusal text."
    )

    outline_prompt = (
        f"Plan a complete {target_pages}-page PDF document for the request: {effective_topic!r}.\n"
        f"Detail level: {effective_detail}.\n"
        f"Generate EXACTLY {body_count} focused body chapters so each chapter cleanly populates one dedicated page.\n"
        "Return JSON:\n"
        "{\n"
        '  "title": "Concise formal document title",\n'
        '  "subtitle": "Clear 1-line subtitle",\n'
        '  "executive_summary": "2-3 sentence overview",\n'
        '  "chapters": [\n'
        "    {\n"
        '      "heading": "Chapter Title",\n'
        '      "focus": "Exact scope of this page",\n'
        '      "visual": "table" | "diagram" | "code" | "none"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        f"Rules: `chapters` MUST have exactly {body_count} distinct items covering fundamentals, architecture, examples, comparisons, edge cases, and summary cleanly."
        + (" Include `" + ("table" if include_tables else "none") + "` and `" + ("diagram" if include_diagrams else "none") + "` visuals across relevant chapters." )
        + revision_block
        + source_rule
    )

    outline = await _call_gemini_json(
        provider=provider,
        model_name=model_name,
        system_prompt=sys_prompt,
        user_prompt=outline_prompt,
    )

    raw_chapters = outline.get("chapters")
    if not isinstance(raw_chapters, list) or not raw_chapters:
        raise FileGenerationError("Gemini failed to produce a valid chapter outline.", status_code=502)

    # Normalize outline to exact body_count entries
    planned_chapters: list[dict] = [c for c in raw_chapters if isinstance(c, dict)][:body_count]
    while len(planned_chapters) < body_count:
        base_idx = len(planned_chapters) + 1
        planned_chapters.append(
            {
                "heading": f"Section {base_idx}: Applied Concepts & Review",
                "focus": f"Key concepts, practical examples, and takeaways for part {base_idx} of {topic[:80]}",
                "visual": "table" if include_tables and base_idx % 2 == 0 else ("diagram" if include_diagrams else "none"),
            }
        )

    # Expand chapters in bounded parallel batches of up to 4 chapters for rich detail without timeouts
    batch_size = 4
    batches = [planned_chapters[i : i + batch_size] for i in range(0, len(planned_chapters), batch_size)]
    sem = asyncio.Semaphore(4)

    async def _expand_batch(batch_items: list[dict], start_num: int) -> list[dict]:
        specs = [
            {
                "chapter_number": start_num + offset,
                "heading": str(item.get("heading") or f"Section {start_num + offset}")[:120],
                "focus": str(item.get("focus") or topic)[:240],
                "suggested_visual": str(item.get("visual") or "none"),
            }
            for offset, item in enumerate(batch_items)
        ]
        prompt = (
            f"Document title: {outline.get('title', effective_topic)!r}. Subject: {effective_topic!r}.\n"
            + (
                f"REVISION INSTRUCTIONS TO APPLY IN EVERY CHAPTER: {follow_up_instructions!r}.\n"
                if follow_up_instructions
                else ""
            )
            + f"Write full, publication-ready content for these {len(specs)} chapter(s), each fitting cleanly on 1 full PDF page (around 180-250 substantive words per chapter; include concrete real-world examples when relevant, clear explanations, and NO hollow filler):\n"
            f"{json.dumps(specs, ensure_ascii=False)}\n\n"
            "Return JSON:\n"
            "{\n"
            '  "expanded": [\n'
            "    {\n"
            '      "heading": "Chapter Title",\n'
            '      "subheading": "Concise Subheading",\n'
            '      "paragraphs": ["Detailed paragraph 1 (60-90 words).", "Detailed paragraph 2 (60-90 words)."],\n'
            '      "bullets": ["Point 1 with brief explanation", "Point 2", "Point 3", "Point 4"],\n'
            '      "table": {"headers": ["Col A", "Col B", "Col C"], "rows": [["r1a", "r1b", "r1c"], ["r2a", "r2b", "r2c"], ["r3a", "r3b", "r3c"]]},\n'
            '      "diagram": {"title": "Flow", "steps": ["Step 1", "Step 2", "Step 3", "Step 4"]},\n'
            '      "code": "Optional concise code snippet when topic involves programming",\n'
            '      "key_takeaway": "1 concise takeaway sentence"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "Rules:\n"
            "- Only populate `table` if relevant and requested; set null otherwise.\n"
            "- Only populate `diagram` if `include_diagrams` applies; set null otherwise.\n"
            "- Keep `bullets` to 3-4 concise items so each chapter stays within 1 page.\n"
            + (f"\nGrounding source excerpts:\n{source_context[:6000]}" if source_context else "")
        )
        async with sem:
            res = await _call_gemini_json(
                provider=provider,
                model_name=model_name,
                system_prompt=sys_prompt,
                user_prompt=prompt,
            )
        exp = res.get("expanded") if isinstance(res.get("expanded"), list) else []
        out_list = []
        for idx, spec in enumerate(specs):
            ch = exp[idx] if idx < len(exp) and isinstance(exp[idx], dict) else {}
            if not ch.get("heading"):
                ch["heading"] = spec["heading"]
            out_list.append(ch)
        return out_list

    expanded_batches = await asyncio.gather(
        *[_expand_batch(b, i * batch_size + 1) for i, b in enumerate(batches)]
    )
    expanded_chapters = [ch for batch in expanded_batches for ch in batch][:body_count]

    used_model = getattr(provider, "last_used_model", "") or model_name
    return {
        "title": str(outline.get("title") or topic[:80]).strip(),
        "subtitle": str(outline.get("subtitle") or "Comprehensive Study & Reference Document").strip(),
        "executive_summary": str(outline.get("executive_summary") or "").strip(),
        "chapters": expanded_chapters,
        "has_toc": has_toc,
        "sources": source_names,
    }, used_model


def _make_vector_flow_drawing(title: str, steps: list[str], compact: bool = False) -> Drawing:
    clean_steps = [str(s).strip()[:32] for s in steps if str(s).strip()][:5]
    if len(clean_steps) < 2:
        clean_steps = ["Input", "Process", "Validate", "Output"]
    n = len(clean_steps)
    width = 468
    height = 76 if compact else 92
    drawing = Drawing(width, height)

    drawing.add(
        Rect(0, 0, width, height, rx=6, ry=6, fillColor=colors.HexColor("#F8FAFC"), strokeColor=colors.HexColor("#CBD5E1"), strokeWidth=0.8)
    )
    if title:
        drawing.add(
            String(10, height - 15, str(title)[:60], fontName="Helvetica-Bold", fontSize=8.5, fillColor=colors.HexColor("#0F172A"))
        )

    gap = 18
    box_w = (width - 24 - gap * (n - 1)) / n
    box_h = 34 if compact else 40
    y = 14 if compact else 18
    palette = ["#0E7490", "#1D4ED8", "#6D28D9", "#047857", "#B45309"]

    for i, label in enumerate(clean_steps):
        x = 12 + i * (box_w + gap)
        fill = colors.HexColor(palette[i % len(palette)])
        drawing.add(Rect(x, y, box_w, box_h, rx=5, ry=5, fillColor=fill, strokeWidth=0))
        # Wrap short label into 2 lines cleanly if needed
        if len(label) > 16 and " " in label:
            mid = len(label) // 2
            split_idx = label.find(" ", mid - 4) if " " in label[max(0, mid - 4) :] else label.rfind(" ")
            line1 = label[:split_idx].strip() if split_idx > 0 else label[:16]
            line2 = label[split_idx + 1 :].strip()[:16] if split_idx > 0 else label[16:32]
            drawing.add(String(x + box_w / 2, y + box_h / 2 + 3, line1, textAnchor="middle", fontName="Helvetica-Bold", fontSize=7.2, fillColor=colors.white))
            drawing.add(String(x + box_w / 2, y + box_h / 2 - 7, line2, textAnchor="middle", fontName="Helvetica-Bold", fontSize=7.2, fillColor=colors.white))
        else:
            drawing.add(String(x + box_w / 2, y + box_h / 2 - 3, label[:18], textAnchor="middle", fontName="Helvetica-Bold", fontSize=7.5, fillColor=colors.white))

        if i < n - 1:
            ax1 = x + box_w + 2
            ax2 = x + box_w + gap - 4
            ay = y + box_h / 2
            drawing.add(Line(ax1, ay, ax2, ay, strokeColor=colors.HexColor("#475569"), strokeWidth=1.2))
            drawing.add(Polygon([ax2, ay + 3, ax2 + 4, ay, ax2, ay - 3], fillColor=colors.HexColor("#475569"), strokeWidth=0))

    return drawing


def _build_pdf_story(
    doc_data: dict,
    *,
    tightness: int = 0,
    include_diagrams: bool = True,
    include_tables: bool = True,
) -> list:
    styles = getSampleStyleSheet()
    navy = colors.HexColor("#0B1120")
    cyan = colors.HexColor("#0891B2")
    slate_dark = colors.HexColor("#1E293B")
    slate_muted = colors.HexColor("#475569")
    soft_bg = colors.HexColor("#F1F5F9")
    border_col = colors.HexColor("#CBD5E1")

    body_font = 10.0 if tightness == 0 else (9.3 if tightness == 1 else 8.6)
    body_leading = 14.0 if tightness == 0 else (12.6 if tightness == 1 else 11.4)
    heading_size = 15.0 if tightness == 0 else (13.5 if tightness == 1 else 12.5)
    para_char_cap = 520 if tightness == 0 else (420 if tightness == 1 else 320)

    title_style = ParagraphStyle("AivoraCoverTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=24, leading=29, textColor=colors.white, spaceAfter=10)
    subtitle_style = ParagraphStyle("AivoraCoverSub", parent=styles["Normal"], fontName="Helvetica", fontSize=12, leading=16, textColor=colors.HexColor("#BAE6FD"))
    h1_style = ParagraphStyle("AivoraH1", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=heading_size, leading=heading_size + 4, textColor=navy, spaceBefore=0, spaceAfter=5)
    h2_style = ParagraphStyle("AivoraH2", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=body_font + 1, leading=body_leading + 1, textColor=cyan, spaceBefore=4, spaceAfter=4)
    body_style = ParagraphStyle("AivoraBody", parent=styles["Normal"], fontName="Helvetica", fontSize=body_font, leading=body_leading, textColor=slate_dark, spaceAfter=5 if tightness == 0 else 3)
    bullet_style = ParagraphStyle("AivoraBullet", parent=body_style, leftIndent=14, firstLineIndent=-8, spaceAfter=3 if tightness == 0 else 2)
    code_style = ParagraphStyle("AivoraCode", parent=styles["Code"], fontName="Courier", fontSize=8.0, leading=10.2, textColor=colors.HexColor("#0F172A"), backColor=colors.HexColor("#F8FAFC"), leftIndent=8, rightIndent=8)
    takeaway_style = ParagraphStyle("AivoraTakeaway", parent=body_style, fontName="Helvetica-BoldOblique", fontSize=body_font - 0.5, leading=body_leading - 1, textColor=colors.HexColor("#0F172A"))

    story: list = []

    # Page 1: Cover Page
    cover_banner = Table(
        [
            [Paragraph(_safe_xml_text(doc_data["title"]), title_style)],
            [Paragraph(_safe_xml_text(doc_data["subtitle"]), subtitle_style)],
        ],
        colWidths=[6.5 * inch],
    )
    cover_banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), navy),
                ("LEFTPADDING", (0, 0), (-1, -1), 22),
                ("RIGHTPADDING", (0, 0), (-1, -1), 22),
                ("TOPPADDING", (0, 0), (0, 0), 28),
                ("BOTTOMPADDING", (0, 1), (0, 1), 26),
                ("LINEBELOW", (0, 1), (0, 1), 4, cyan),
            ]
        )
    )
    story.append(Spacer(1, 0.45 * inch))
    story.append(cover_banner)
    story.append(Spacer(1, 0.35 * inch))

    if doc_data.get("executive_summary"):
        story.append(Paragraph("Executive Overview", h2_style))
        story.append(Paragraph(_safe_xml_text(doc_data["executive_summary"]), body_style))
        story.append(Spacer(1, 0.25 * inch))

    meta_rows = [
        ["Document Sections", str(len(doc_data["chapters"]))],
        ["Prepared By", "AIVORA AI Assistant (Think Beyond. Ask Aivora.)"],
        ["Generated On", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")],
        ["Source Documents", ", ".join(doc_data["sources"]) if doc_data.get("sources") else "AI Knowledge Synthesis"],
    ]
    meta_table = Table([[Paragraph(f"<b>{_safe_xml_text(k)}</b>", body_style), Paragraph(_safe_xml_text(v), body_style)] for k, v in meta_rows], colWidths=[1.8 * inch, 4.7 * inch])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), soft_bg),
                ("GRID", (0, 0), (-1, -1), 0.5, border_col),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    story.append(meta_table)

    chapters = doc_data.get("chapters") or []
    has_toc = bool(doc_data.get("has_toc"))

    if has_toc and chapters:
        story.append(PageBreak())
        story.append(Paragraph("Table of Contents", h1_style))
        story.append(Spacer(1, 0.1 * inch))
        toc_font = 8.4 if len(chapters) > 16 else 9.5
        toc_pad = 3 if len(chapters) > 16 else 5
        toc_cell = ParagraphStyle("TocCell", parent=body_style, fontSize=toc_font, leading=toc_font + 2.5, spaceAfter=0)
        toc_rows = [[Paragraph("<b>Section</b>", toc_cell), Paragraph("<b>Page</b>", toc_cell)]]
        for idx, ch in enumerate(chapters, start=1):
            heading_txt = f"{idx}. {str(ch.get('heading') or f'Section {idx}')[:78]}"
            page_num = idx + 2
            toc_rows.append([Paragraph(_safe_xml_text(heading_txt), toc_cell), Paragraph(str(page_num), toc_cell)])
        toc_table = Table(toc_rows, colWidths=[5.7 * inch, 0.8 * inch])
        toc_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), navy),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft_bg]),
                    ("GRID", (0, 0), (-1, -1), 0.4, border_col),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), toc_pad),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), toc_pad),
                    ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ]
            )
        )
        story.append(toc_table)

    # Body Chapters: 1 chapter per dedicated page
    for idx, ch in enumerate(chapters, start=1):
        if idx > 1 or has_toc or len(chapters) > 0:
            story.append(PageBreak())

        heading_bar = Table(
            [[Paragraph(_safe_xml_text(f"{idx}. {ch.get('heading') or f'Section {idx}'}"), h1_style)]],
            colWidths=[6.5 * inch],
        )
        heading_bar.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ECFEFF")),
                    ("LINEABOVE", (0, 0), (-1, 0), 2.5, cyan),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(heading_bar)
        story.append(Spacer(1, 0.08 * inch))

        if ch.get("subheading"):
            story.append(Paragraph(_safe_xml_text(ch["subheading"]), h2_style))

        paras = [p for p in (ch.get("paragraphs") or []) if str(p).strip()]
        if not paras:
            paras = [f"This section covers the core concepts, principles, and practical considerations of {ch.get('heading', doc_data['title'])}."]
        max_paras = 3 if tightness == 0 else 2
        for p in paras[:max_paras]:
            story.append(Paragraph(_safe_xml_text(str(p).strip()[:para_char_cap]), body_style))

        bullets = [str(b).strip() for b in (ch.get("bullets") or []) if str(b).strip()]
        for b in bullets[: (4 if tightness < 2 else 3)]:
            story.append(Paragraph(f"&bull; {_safe_xml_text(b[:160])}", bullet_style))

        # Vector diagram when provided
        diagram = ch.get("diagram") if include_diagrams and isinstance(ch.get("diagram"), dict) else None
        if diagram and diagram.get("steps"):
            story.append(Spacer(1, 0.06 * inch))
            story.append(
                _make_vector_flow_drawing(
                    str(diagram.get("title") or ch.get("heading") or "Process Flow"),
                    diagram.get("steps") or [],
                    compact=(tightness > 0),
                )
            )
            story.append(Spacer(1, 0.06 * inch))

        # Styled comparison table when provided
        tbl_spec = ch.get("table") if include_tables and isinstance(ch.get("table"), dict) else None
        if tbl_spec and tbl_spec.get("headers") and tbl_spec.get("rows") and tightness < 2:
            headers = [str(h)[:28] for h in (tbl_spec.get("headers") or [])[:4]]
            rows = [[str(c)[:65] for c in r[: len(headers)]] for r in (tbl_spec.get("rows") or [])[:4] if isinstance(r, list)]
            if headers and rows:
                t_style = ParagraphStyle("TblCell", parent=body_style, fontSize=8.3, leading=10.2, spaceAfter=0)
                t_data = [[Paragraph(f"<b>{_safe_xml_text(h)}</b>", ParagraphStyle("TblHdr", parent=t_style, textColor=colors.white)) for h in headers]]
                for r in rows:
                    while len(r) < len(headers):
                        r.append("")
                    t_data.append([Paragraph(_safe_xml_text(c), t_style) for c in r])
                col_w = (6.5 * inch) / len(headers)
                rl_tbl = Table(t_data, colWidths=[col_w] * len(headers))
                rl_tbl.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, 0), slate_dark),
                            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft_bg]),
                            ("GRID", (0, 0), (-1, -1), 0.4, border_col),
                            ("LEFTPADDING", (0, 0), (-1, -1), 6),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                            ("TOPPADDING", (0, 0), (-1, -1), 4),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ]
                    )
                )
                story.append(Spacer(1, 0.05 * inch))
                story.append(rl_tbl)

        if ch.get("code") and tightness == 0:
            code_lines = str(ch["code"]).strip().splitlines()[:8]
            code_html = "<br/>".join(_safe_xml_text(line[:86]) for line in code_lines)
            story.append(Spacer(1, 0.05 * inch))
            story.append(Paragraph(code_html, code_style))

        if ch.get("key_takeaway"):
            story.append(Spacer(1, 0.08 * inch))
            takeaway_box = Table(
                [[Paragraph(f"Key Takeaway: {_safe_xml_text(str(ch['key_takeaway'])[:190])}", takeaway_style)]],
                colWidths=[6.5 * inch],
            )
            takeaway_box.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F5F3FF")),
                        ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor("#7C3AED")),
                        ("LEFTPADDING", (0, 0), (-1, -1), 10),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                        ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ]
                )
            )
            story.append(takeaway_box)

    return story


def _render_pdf_bytes(
    doc_data: dict,
    *,
    target_pages: int,
    include_diagrams: bool,
    include_tables: bool,
) -> tuple[bytes, int]:
    title_text = (doc_data.get("title") or "AIVORA Document")[:64]

    def _compile(story_items: list, known_total: Optional[int] = None) -> bytes:
        buf = io.BytesIO()
        doc = SimpleDocTemplate(
            buf,
            pagesize=LETTER,
            leftMargin=0.95 * inch,
            rightMargin=0.95 * inch,
            topMargin=0.8 * inch,
            bottomMargin=0.75 * inch,
            title=title_text,
            author="AIVORA AI Assistant",
        )

        def _on_page(canvas, doc_obj):
            page_num = canvas.getPageNumber()
            canvas.saveState()
            if page_num > 1:
                canvas.setStrokeColor(colors.HexColor("#CBD5E1"))
                canvas.setLineWidth(0.6)
                canvas.line(0.95 * inch, 10.35 * inch, 7.55 * inch, 10.35 * inch)
                canvas.setFont("Helvetica-Bold", 8)
                canvas.setFillColor(colors.HexColor("#475569"))
                canvas.drawString(0.95 * inch, 10.43 * inch, f"AIVORA  |  {title_text}")
            canvas.line(0.95 * inch, 0.58 * inch, 7.55 * inch, 0.58 * inch)
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(colors.HexColor("#64748B"))
            canvas.drawString(0.95 * inch, 0.43 * inch, "Think Beyond. Ask Aivora.")
            footer_right = f"Page {page_num} of {known_total}" if known_total else f"Page {page_num}"
            canvas.drawRightString(7.55 * inch, 0.43 * inch, footer_right)
            canvas.restoreState()

        doc.build(story_items, onFirstPage=_on_page, onLaterPages=_on_page)
        return buf.getvalue()

    chosen_tightness = 0
    raw_bytes = b""
    actual_pages = 0

    for t in (0, 1, 2):
        story = _build_pdf_story(
            doc_data,
            tightness=t,
            include_diagrams=include_diagrams,
            include_tables=include_tables,
        )
        candidate_bytes = _compile(story)
        with pymupdf.open(stream=candidate_bytes, filetype="pdf") as pdf:
            actual_pages = len(pdf)
        chosen_tightness = t
        raw_bytes = candidate_bytes
        if actual_pages <= target_pages:
            break

    # Final pass stamps "Page X of Y" cleanly with exact total page count
    final_story = _build_pdf_story(
        doc_data,
        tightness=chosen_tightness,
        include_diagrams=include_diagrams,
        include_tables=include_tables,
    )
    final_bytes = _compile(final_story, known_total=actual_pages)
    with pymupdf.open(stream=final_bytes, filetype="pdf") as pdf:
        verified_pages = len(pdf)
    return final_bytes, verified_pages


async def generate_pdf_file(
    *,
    topic: str,
    current_user: User,
    db: Session,
    page_count: Optional[int] = None,
    language: str = "auto",
    detail_level: str = "balanced",
    document_ids: Optional[list[int]] = None,
    inline_sources: Optional[list[dict[str, Any]]] = None,
    include_diagrams: bool = True,
    include_tables: bool = True,
    previous_file_id: Optional[int] = None,
    conversation_id: Optional[int] = None,
    follow_up_instructions: Optional[str] = None,
    previous_context: Optional[dict[str, Any]] = None,
    model_override: Optional[str] = None,
) -> dict:
    started = time.perf_counter()
    prior_context, resolved_parent_id = _resolve_previous_document_context(
        db=db,
        user_id=current_user.id,
        previous_file_id=previous_file_id,
        previous_context=previous_context,
        conversation_id=conversation_id,
        file_format="pdf",
        is_revision=bool(previous_file_id or previous_context or follow_up_instructions),
    )
    if resolved_parent_id is not None and conversation_id is None and isinstance(prior_context, dict):
        conversation_id = prior_context.get("conversation_id")
    resolved_conv_id = _resolve_or_create_conversation(
        db=db,
        user_id=current_user.id,
        conversation_id=conversation_id,
        title_hint=(prior_context or {}).get("title") or topic,
    )
    resolved_page_count = page_count or (prior_context.get("page_count") or prior_context.get("count") if prior_context else None) or 8
    target_pages = max(1, min(40, int(resolved_page_count)))
    source_names, source_context = _collect_source_context(
        db=db,
        user_id=current_user.id,
        document_ids=document_ids or [],
        inline_sources=inline_sources or [],
    )
    if prior_context and not source_names and prior_context.get("sources"):
        source_names = list(prior_context["sources"])

    effective_topic = str((prior_context or {}).get("topic") or topic).strip()

    doc_data, used_model = await _plan_pdf_content(
        topic=effective_topic,
        target_pages=target_pages,
        language=language,
        detail_level=detail_level,
        include_diagrams=include_diagrams,
        include_tables=include_tables,
        source_names=source_names,
        source_context=source_context,
        model_override=model_override,
        prior_context=prior_context,
        follow_up_instructions=follow_up_instructions or (topic if prior_context else None),
    )

    pdf_bytes, actual_pages = await asyncio.to_thread(
        _render_pdf_bytes,
        doc_data,
        target_pages=target_pages,
        include_diagrams=include_diagrams,
        include_tables=include_tables,
    )

    settings = get_settings()
    filename = _slug_filename(doc_data["title"], "pdf")
    storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, current_user.id, "generated_files")
    unique_path = storage_dir / f"{uuid.uuid4().hex[:10]}_{filename}"
    unique_path.write_bytes(pdf_bytes)

    chapters_summary = [
        {
            "heading": str(ch.get("heading") or "")[:120],
            "subheading": str(ch.get("subheading") or "")[:120],
            "takeaway": str(ch.get("key_takeaway") or "")[:180],
        }
        for ch in (doc_data.get("chapters") or [])
    ]
    stored_ctx = {
        "file_format": "pdf",
        "title": doc_data["title"][:250],
        "subtitle": doc_data.get("subtitle", "")[:250],
        "topic": effective_topic[:500],
        "original_request": (prior_context or {}).get("original_request") or topic[:500],
        "follow_up_instructions": follow_up_instructions,
        "page_count": actual_pages,
        "sources": source_names,
        "chapters_summary": chapters_summary,
    }

    row = GeneratedFile(
        user_id=current_user.id,
        conversation_id=resolved_conv_id,
        filename=filename,
        stored_path=str(unique_path),
        file_format="pdf",
        mime_type=PDF_MIME,
        file_size=len(pdf_bytes),
        title=doc_data["title"][:250],
        page_count=actual_pages,
        parent_file_id=resolved_parent_id,
        context_json=stored_ctx,
    )
    db.add(row)
    db.flush()

    stored_ctx["file_id"] = row.id
    stored_ctx["conversation_id"] = resolved_conv_id
    stored_ctx["owner_user_id"] = current_user.id
    row.context_json = stored_ctx
    db.commit()
    db.refresh(row)

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    logger.info(
        "Generated PDF file (user=%s, conversation_id=%s, file_id=%s, parent_file_id=%s, requested_pages=%s, actual_pages=%s, bytes=%s)",
        current_user.id,
        resolved_conv_id,
        row.id,
        resolved_parent_id,
        target_pages,
        actual_pages,
        len(pdf_bytes),
    )

    return {
        "file_id": row.id,
        "conversation_id": resolved_conv_id,
        "owner_user_id": current_user.id,
        "parent_file_id": resolved_parent_id,
        "filename": row.filename,
        "file_format": "pdf",
        "mime_type": PDF_MIME,
        "file_size": row.file_size,
        "title": row.title,
        "page_count": actual_pages,
        "requested_count": target_pages,
        "slide_count": None,
        "download_url": f"/api/files/generated/{row.id}/download",
        "preview_url": f"/api/files/generated/{row.id}/download?inline=1",
        "model": used_model,
        "generation_time_ms": elapsed_ms,
        "document_context": stored_ctx,
        "caption": f"{'Expanded and generated' if prior_context else 'Generated'} **{row.filename}** ({actual_pages} pages) with **{used_model}**.",
    }


async def _plan_pptx_content(
    *,
    topic: str,
    target_slides: int,
    language: str,
    detail_level: str,
    include_diagrams: bool,
    source_names: list[str],
    source_context: str,
    model_override: Optional[str],
    prior_context: Optional[dict[str, Any]] = None,
    follow_up_instructions: Optional[str] = None,
) -> tuple[dict, str]:
    provider = get_active_provider()
    model_name = (model_override or get_effective_default_model()).strip()

    has_agenda = target_slides >= 6
    middle_count = max(1, target_slides - (4 if has_agenda else 3))

    orig_topic, revision_block = _build_revision_grounding_prompt(
        prior_context=prior_context,
        follow_up_instructions=follow_up_instructions,
    )
    effective_topic = orig_topic or topic
    effective_detail = "detailed" if revision_block else detail_level

    source_rule = ""
    if source_context:
        source_rule = (
            f"\nSOURCE DOCUMENT GROUNDING (MANDATORY):\n"
            f"Source files: {', '.join(source_names)}.\n"
            "Derive slide facts and insights faithfully from the provided source content below. Do NOT invent missing information.\n"
            f"---\n{source_context}\n---\n"
        )

    sys_prompt = (
        "You are an executive presentation designer and subject-matter specialist creating clean PowerPoint slides for AIVORA.\n"
        f"{_language_instruction(language)}\n"
        "Output ONLY valid JSON matching the requested schema. Do NOT claim inability to create files and do NOT write python-pptx code."
    )

    outline_prompt = (
        f"Create a {target_slides}-slide PowerPoint presentation outline for: {effective_topic!r}.\n"
        f"Detail level: {effective_detail}.\n"
        f"Generate metadata for Slide 1 (title slide){', Slide 2 (agenda)' if has_agenda else ''}, "
        f"EXACTLY {middle_count} core content slides, a Conclusion slide, and a References slide.\n"
        "Return JSON:\n"
        "{\n"
        '  "title": "Presentation Title",\n'
        '  "subtitle": "Clear Subtitle",\n'
        '  "agenda_items": ["Topic 1", "Topic 2", "Topic 3", "Topic 4"],\n'
        '  "content_slides": [\n'
        "    {\n"
        '      "title": "Slide Title",\n'
        '      "layout": "split" | "diagram" | "table" | "chart" | "cards",\n'
        '      "bullets": ["Concise point 1 (max 14 words)", "Point 2", "Point 3", "Point 4"],\n'
        '      "callout": "Short highlight/example/summary card text",\n'
        '      "diagram_steps": ["Step 1", "Step 2", "Step 3", "Step 4"],\n'
        '      "table": {"headers": ["Dimension", "Detail", "Benefit"], "rows": [["A", "B", "C"], ["D", "E", "F"], ["G", "H", "I"]]},\n'
        '      "chart": {"title": "Key Comparison", "categories": ["A", "B", "C", "D"], "series_name": "Score", "values": [45, 70, 85, 92]},\n'
        '      "speaker_notes": "2-sentence presenter script"\n'
        "    }\n"
        "  ],\n"
        '  "conclusion": {\n'
        '    "title": "Conclusion & Key Takeaways",\n'
        '    "takeaways": ["Takeaway 1", "Takeaway 2", "Takeaway 3", "Takeaway 4"],\n'
        '    "closing_note": "Actionable closing summary"\n'
        "  },\n"
        '  "references": ["Reference 1", "Reference 2", "Reference 3"]\n'
        "}\n"
        f"Rules: `content_slides` MUST contain EXACTLY {middle_count} distinct slides. "
        + ("Include at least one `diagram` slide and one `chart` or `table` slide cleanly matching the topic." if include_diagrams else "Vary between `split`, `table`, and `cards` layouts.")
        + revision_block
        + source_rule
    )

    data = await _call_gemini_json(
        provider=provider,
        model_name=model_name,
        system_prompt=sys_prompt,
        user_prompt=outline_prompt,
    )

    raw_mid = data.get("content_slides") if isinstance(data.get("content_slides"), list) else []
    mid_slides: list[dict] = [s for s in raw_mid if isinstance(s, dict)][:middle_count]

    # Expand in a second call if Gemini returned too few middle slides (e.g. for 20-slide decks)
    if len(mid_slides) < middle_count:
        needed = middle_count - len(mid_slides)
        existing_titles = [s.get("title", "") for s in mid_slides]
        more_prompt = (
            f"Presentation topic: {data.get('title', topic)!r}. Existing slide titles: {existing_titles}.\n"
            f"Generate EXACTLY {needed} additional distinct middle slides with the same JSON object shape inside `{{\"additional_slides\": [...]}}`."
        )
        more_res = await _call_gemini_json(
            provider=provider,
            model_name=model_name,
            system_prompt=sys_prompt,
            user_prompt=more_prompt,
        )
        extra = [s for s in (more_res.get("additional_slides") or []) if isinstance(s, dict)]
        mid_slides.extend(extra[:needed])

    while len(mid_slides) < middle_count:
        idx = len(mid_slides) + 1
        mid_slides.append(
            {
                "title": f"Deep Dive Part {idx}: {topic[:45]}",
                "layout": "split",
                "bullets": [
                    f"Core concept focus {idx}",
                    "Key design considerations and trade-offs",
                    "Real-world engineering applications",
                    "Best practices and verification",
                ],
                "callout": f"Practical application highlight for module {idx}.",
                "speaker_notes": f"Discuss module {idx} concepts for {topic}.",
            }
        )

    conclusion = data.get("conclusion") if isinstance(data.get("conclusion"), dict) else {}
    refs = data.get("references") if isinstance(data.get("references"), list) else []
    if source_names and not any(s in " ".join(str(r) for r in refs) for s in source_names):
        refs = [f"Uploaded Source Document: {s}" for s in source_names] + list(refs)
    if not refs:
        refs = [
            f"Core literature & technical standards on {data.get('title', topic)[:60]}",
            "AIVORA Structured Research Synthesis (Gemini)",
        ]

    used_model = getattr(provider, "last_used_model", "") or model_name
    return {
        "title": str(data.get("title") or topic[:80]).strip(),
        "subtitle": str(data.get("subtitle") or "Prepared by AIVORA — Think Beyond. Ask Aivora.").strip(),
        "has_agenda": has_agenda,
        "agenda_items": [str(a)[:70] for a in (data.get("agenda_items") or [])[:6] if str(a).strip()],
        "content_slides": mid_slides[:middle_count],
        "conclusion": conclusion,
        "references": [str(r)[:140] for r in refs[:7] if str(r).strip()],
    }, used_model


def _style_slide_header(slide, title_text: str, slide_num: int, total_slides: int):
    navy = RGBColor(11, 17, 32)
    cyan = RGBColor(6, 182, 212)
    muted = RGBColor(100, 116, 139)
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(248, 250, 252)

    hdr = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.92))
    hdr.fill.solid()
    hdr.fill.fore_color.rgb = navy
    hdr.line.fill.background()

    accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0.92), Inches(13.333), Inches(0.05))
    accent.fill.solid()
    accent.fill.fore_color.rgb = cyan
    accent.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.18), Inches(12.1), Inches(0.6))
    p = tb.text_frame.paragraphs[0]
    p.text = title_text[:85]
    p.font.name = "Calibri"
    p.font.size = Pt(24)
    p.font.bold = True
    p.font.color.rgb = RGBColor(255, 255, 255)

    ftr = slide.shapes.add_textbox(Inches(0.6), Inches(7.08), Inches(12.1), Inches(0.3))
    fp = ftr.text_frame.paragraphs[0]
    fp.text = f"AIVORA  |  Think Beyond. Ask Aivora.                                                    Slide {slide_num} of {total_slides}"
    fp.font.name = "Calibri"
    fp.font.size = Pt(10)
    fp.font.color.rgb = muted


def _render_pptx_bytes(deck_data: dict, target_slides: int) -> tuple[bytes, int]:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    navy = RGBColor(11, 17, 32)
    card_bg = RGBColor(255, 255, 255)
    dark_text = RGBColor(30, 41, 59)
    cyan = RGBColor(8, 145, 178)
    violet = RGBColor(109, 40, 217)
    slate_border = RGBColor(203, 213, 225)

    # Slide 1: Title Slide
    s1 = prs.slides.add_slide(blank_layout)
    bg1 = s1.background
    bg1.fill.solid()
    bg1.fill.fore_color.rgb = navy

    bar = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.8), Inches(1.4), Inches(1.4), Inches(0.09))
    bar.fill.solid()
    bar.fill.fore_color.rgb = cyan
    bar.line.fill.background()

    badge = s1.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(0.85), Inches(2.5), Inches(0.38))
    badge.fill.solid()
    badge.fill.fore_color.rgb = RGBColor(23, 37, 84)
    badge.line.color.rgb = cyan
    bp = badge.text_frame.paragraphs[0]
    bp.text = "AIVORA PRESENTATION"
    bp.alignment = PP_ALIGN.CENTER
    bp.font.size = Pt(11)
    bp.font.bold = True
    bp.font.color.rgb = RGBColor(103, 232, 249)

    title_box = s1.shapes.add_textbox(Inches(0.8), Inches(1.8), Inches(11.6), Inches(2.2))
    tp = title_box.text_frame
    tp.word_wrap = True
    p0 = tp.paragraphs[0]
    p0.text = deck_data["title"][:100]
    p0.font.name = "Calibri"
    p0.font.size = Pt(40)
    p0.font.bold = True
    p0.font.color.rgb = RGBColor(255, 255, 255)

    sub_box = s1.shapes.add_textbox(Inches(0.8), Inches(4.1), Inches(11.2), Inches(1.2))
    sp = sub_box.text_frame
    sp.word_wrap = True
    p1 = sp.paragraphs[0]
    p1.text = deck_data["subtitle"][:150]
    p1.font.name = "Calibri"
    p1.font.size = Pt(20)
    p1.font.color.rgb = RGBColor(186, 230, 253)

    foot = s1.shapes.add_textbox(Inches(0.8), Inches(6.4), Inches(11.5), Inches(0.5))
    fp = foot.text_frame.paragraphs[0]
    fp.text = f"Generated on {datetime.now(timezone.utc).strftime('%Y-%m-%d')}  •  Think Beyond. Ask Aivora."
    fp.font.size = Pt(12)
    fp.font.color.rgb = RGBColor(148, 163, 184)

    slide_counter = 1

    # Slide 2 (Optional Agenda)
    if deck_data.get("has_agenda"):
        slide_counter += 1
        sa = prs.slides.add_slide(blank_layout)
        _style_slide_header(sa, "Presentation Agenda", slide_counter, target_slides)
        agenda = deck_data.get("agenda_items") or [s.get("title", "Module") for s in deck_data["content_slides"][:6]]
        agenda = agenda[:6]
        cols = 2
        card_w = Inches(5.8)
        card_h = Inches(1.45)
        for i, item in enumerate(agenda):
            r = i // cols
            c = i % cols
            x = Inches(0.65) + c * Inches(6.2)
            y = Inches(1.35) + r * Inches(1.75)
            card = sa.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, card_w, card_h)
            card.fill.solid()
            card.fill.fore_color.rgb = card_bg
            card.line.color.rgb = slate_border
            tf = card.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.22)
            tf.margin_top = Inches(0.22)
            cp = tf.paragraphs[0]
            cp.text = f"0{i + 1}  {item[:64]}"
            cp.font.size = Pt(17)
            cp.font.bold = True
            cp.font.color.rgb = dark_text

    # Middle Content Slides
    for s_data in deck_data.get("content_slides") or []:
        slide_counter += 1
        sl = prs.slides.add_slide(blank_layout)
        _style_slide_header(sl, str(s_data.get("title") or f"Section {slide_counter}"), slide_counter, target_slides)

        layout = str(s_data.get("layout") or "split").lower()
        bullets = [str(b).strip()[:120] for b in (s_data.get("bullets") or []) if str(b).strip()][:5]
        if not bullets:
            bullets = ["Core principle overview", "Architecture and practical workflow", "Key trade-offs and outcomes"]
        callout = str(s_data.get("callout") or "").strip()[:240]

        if layout == "diagram" and s_data.get("diagram_steps"):
            steps = [str(st).strip()[:36] for st in s_data["diagram_steps"] if str(st).strip()][:5]
            if len(steps) < 2:
                steps = ["Input", "Process", "Validate", "Output"]
            n = len(steps)
            gap = 0.35
            box_w = (12.0 - gap * (n - 1)) / n
            palette = [cyan, RGBColor(29, 78, 216), violet, RGBColor(4, 120, 87), RGBColor(180, 83, 9)]
            for idx, st in enumerate(steps):
                x = Inches(0.65 + idx * (box_w + gap))
                shp = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, Inches(1.55), Inches(box_w), Inches(1.65))
                shp.fill.solid()
                shp.fill.fore_color.rgb = palette[idx % len(palette)]
                shp.line.fill.background()
                tf = shp.text_frame
                tf.word_wrap = True
                p = tf.paragraphs[0]
                p.text = f"{idx + 1}. {st}"
                p.alignment = PP_ALIGN.CENTER
                p.font.size = Pt(14)
                p.font.bold = True
                p.font.color.rgb = RGBColor(255, 255, 255)
                if idx < n - 1:
                    arr = sl.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(0.65 + idx * (box_w + gap) + box_w + 0.05), Inches(2.22), Inches(gap - 0.1), Inches(0.32))
                    arr.fill.solid()
                    arr.fill.fore_color.rgb = RGBColor(100, 116, 139)
                    arr.line.fill.background()

            # Add concise bullets below diagram
            blt_card = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.65), Inches(3.6), Inches(12.0), Inches(3.1))
            blt_card.fill.solid()
            blt_card.fill.fore_color.rgb = card_bg
            blt_card.line.color.rgb = slate_border
            tf = blt_card.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.3)
            tf.margin_top = Inches(0.2)
            for bi, b in enumerate(bullets[:4]):
                bp = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
                bp.text = f"•  {b}"
                bp.space_after = Pt(10)
                bp.font.size = Pt(15)
                bp.font.color.rgb = dark_text

        elif layout == "chart" and isinstance(s_data.get("chart"), dict) and s_data["chart"].get("categories") and s_data["chart"].get("values"):
            ch_spec = s_data["chart"]
            cats = [str(c)[:20] for c in ch_spec["categories"][:5]]
            vals = []
            for v in ch_spec["values"][: len(cats)]:
                try:
                    vals.append(float(v))
                except Exception:
                    vals.append(50.0)
            while len(vals) < len(cats):
                vals.append(50.0)
            chart_data = CategoryChartData()
            chart_data.categories = cats
            chart_data.add_series(str(ch_spec.get("series_name") or "Metric")[:24], vals)
            sl.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.65), Inches(1.4), Inches(6.9), Inches(5.3), chart_data)

            side = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(7.85), Inches(1.4), Inches(4.8), Inches(5.3))
            side.fill.solid()
            side.fill.fore_color.rgb = card_bg
            side.line.color.rgb = slate_border
            tf = side.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.25)
            tf.margin_top = Inches(0.25)
            hp = tf.paragraphs[0]
            hp.text = str(ch_spec.get("title") or "Key Insights")[:45]
            hp.font.size = Pt(16)
            hp.font.bold = True
            hp.font.color.rgb = cyan
            hp.space_after = Pt(12)
            for b in bullets[:4]:
                bp = tf.add_paragraph()
                bp.text = f"•  {b}"
                bp.space_after = Pt(10)
                bp.font.size = Pt(14)
                bp.font.color.rgb = dark_text

        elif layout == "table" and isinstance(s_data.get("table"), dict) and s_data["table"].get("headers") and s_data["table"].get("rows"):
            headers = [str(h)[:28] for h in s_data["table"]["headers"][:4]]
            rows = [[str(c)[:55] for c in r[: len(headers)]] for r in s_data["table"]["rows"][:5] if isinstance(r, list)]
            if headers and rows:
                t_shape = sl.shapes.add_table(len(rows) + 1, len(headers), Inches(0.65), Inches(1.45), Inches(12.0), Inches(4.2))
                tbl = t_shape.table
                for ci, h in enumerate(headers):
                    cell = tbl.cell(0, ci)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = navy
                    p = cell.text_frame.paragraphs[0]
                    p.text = h
                    p.font.size = Pt(14)
                    p.font.bold = True
                    p.font.color.rgb = RGBColor(255, 255, 255)
                for ri, row in enumerate(rows, start=1):
                    while len(row) < len(headers):
                        row.append("")
                    for ci, val in enumerate(row):
                        cell = tbl.cell(ri, ci)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = RGBColor(241, 245, 249) if ri % 2 == 0 else card_bg
                        p = cell.text_frame.paragraphs[0]
                        p.text = val
                        p.font.size = Pt(13)
                        p.font.color.rgb = dark_text
                if callout:
                    cbox = sl.shapes.add_textbox(Inches(0.65), Inches(5.85), Inches(12.0), Inches(0.95))
                    cp = cbox.text_frame.paragraphs[0]
                    cbox.text_frame.word_wrap = True
                    cp.text = f"Summary: {callout}"
                    cp.font.size = Pt(14)
                    cp.font.bold = True
                    cp.font.color.rgb = cyan

        elif layout == "cards":
            cards_list = bullets[:4]
            card_w = Inches(5.8)
            card_h = Inches(2.45)
            for idx, b in enumerate(cards_list):
                r = idx // 2
                c = idx % 2
                x = Inches(0.65) + c * Inches(6.2)
                y = Inches(1.45) + r * Inches(2.75)
                crd = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, card_w, card_h)
                crd.fill.solid()
                crd.fill.fore_color.rgb = card_bg
                crd.line.color.rgb = cyan if idx % 2 == 0 else violet
                tf = crd.text_frame
                tf.word_wrap = True
                tf.margin_left = Inches(0.25)
                tf.margin_top = Inches(0.25)
                p = tf.paragraphs[0]
                p.text = f"Point {idx + 1}"
                p.font.size = Pt(13)
                p.font.bold = True
                p.font.color.rgb = cyan if idx % 2 == 0 else violet
                p.space_after = Pt(8)
                p2 = tf.add_paragraph()
                p2.text = b
                p2.font.size = Pt(16)
                p2.font.color.rgb = dark_text

        else:
            # Split layout: Left main bullets card, Right highlight/example panel
            left_w = Inches(7.7) if callout else Inches(12.0)
            left_card = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.65), Inches(1.45), left_w, Inches(5.2))
            left_card.fill.solid()
            left_card.fill.fore_color.rgb = card_bg
            left_card.line.color.rgb = slate_border
            tf = left_card.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.3)
            tf.margin_top = Inches(0.3)
            for bi, b in enumerate(bullets):
                bp = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
                bp.text = f"•  {b}"
                bp.space_after = Pt(14)
                bp.font.size = Pt(16)
                bp.font.color.rgb = dark_text

            if callout:
                right_card = sl.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(8.65), Inches(1.45), Inches(4.0), Inches(5.2))
                right_card.fill.solid()
                right_card.fill.fore_color.rgb = RGBColor(239, 246, 255)
                right_card.line.color.rgb = cyan
                rtf = right_card.text_frame
                rtf.word_wrap = True
                rtf.margin_left = Inches(0.25)
                rtf.margin_top = Inches(0.3)
                rp0 = rtf.paragraphs[0]
                rp0.text = "Key Insight / Example"
                rp0.font.size = Pt(15)
                rp0.font.bold = True
                rp0.font.color.rgb = cyan
                rp0.space_after = Pt(12)
                rp1 = rtf.add_paragraph()
                rp1.text = callout
                rp1.font.size = Pt(15)
                rp1.font.color.rgb = dark_text

        notes = str(s_data.get("speaker_notes") or "").strip()
        if notes:
            sl.notes_slide.notes_text_frame.text = notes

    # Conclusion Slide
    slide_counter += 1
    sc = prs.slides.add_slide(blank_layout)
    conc = deck_data.get("conclusion") or {}
    _style_slide_header(sc, str(conc.get("title") or "Conclusion & Key Takeaways"), slide_counter, target_slides)
    takeaways = [str(t).strip()[:130] for t in (conc.get("takeaways") or []) if str(t).strip()][:5]
    if not takeaways:
        takeaways = [f"Core mastery of {deck_data['title']}", "Practical real-world integration", "Continue iterative exploration"]
    c_card = sc.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.65), Inches(1.45), Inches(12.0), Inches(4.3))
    c_card.fill.solid()
    c_card.fill.fore_color.rgb = card_bg
    c_card.line.color.rgb = cyan
    ctf = c_card.text_frame
    ctf.word_wrap = True
    ctf.margin_left = Inches(0.35)
    ctf.margin_top = Inches(0.3)
    for ti, t in enumerate(takeaways):
        tp = ctf.paragraphs[0] if ti == 0 else ctf.add_paragraph()
        tp.text = f"✓  {t}"
        tp.space_after = Pt(14)
        tp.font.size = Pt(17)
        tp.font.color.rgb = dark_text
    closing = str(conc.get("closing_note") or "Thank you! Questions & Discussion.").strip()
    cl_box = sc.shapes.add_textbox(Inches(0.65), Inches(6.05), Inches(12.0), Inches(0.65))
    cp = cl_box.text_frame.paragraphs[0]
    cp.text = closing[:150]
    cp.font.size = Pt(17)
    cp.font.bold = True
    cp.font.color.rgb = violet

    # Final References Slide (ensuring exact slide count)
    while slide_counter < target_slides:
        slide_counter += 1
        sr = prs.slides.add_slide(blank_layout)
        _style_slide_header(sr, "References & Sources", slide_counter, target_slides)
        refs = deck_data.get("references") or ["Core literature and documentation on the topic."]
        r_card = sr.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.65), Inches(1.45), Inches(12.0), Inches(5.1))
        r_card.fill.solid()
        r_card.fill.fore_color.rgb = card_bg
        r_card.line.color.rgb = slate_border
        rtf = r_card.text_frame
        rtf.word_wrap = True
        rtf.margin_left = Inches(0.35)
        rtf.margin_top = Inches(0.3)
        for ri, ref in enumerate(refs[:7]):
            rp = rtf.paragraphs[0] if ri == 0 else rtf.add_paragraph()
            rp.text = f"[{ri + 1}]  {ref}"
            rp.space_after = Pt(14)
            rp.font.size = Pt(15)
            rp.font.color.rgb = dark_text

    out = io.BytesIO()
    prs.save(out)
    pptx_bytes = out.getvalue()
    verified_slides = len(Presentation(io.BytesIO(pptx_bytes)).slides)
    return pptx_bytes, verified_slides


async def generate_pptx_file(
    *,
    topic: str,
    current_user: User,
    db: Session,
    slide_count: Optional[int] = None,
    language: str = "auto",
    detail_level: str = "balanced",
    document_ids: Optional[list[int]] = None,
    inline_sources: Optional[list[dict[str, Any]]] = None,
    include_diagrams: bool = True,
    previous_file_id: Optional[int] = None,
    conversation_id: Optional[int] = None,
    follow_up_instructions: Optional[str] = None,
    previous_context: Optional[dict[str, Any]] = None,
    model_override: Optional[str] = None,
) -> dict:
    started = time.perf_counter()
    prior_context, resolved_parent_id = _resolve_previous_document_context(
        db=db,
        user_id=current_user.id,
        previous_file_id=previous_file_id,
        previous_context=previous_context,
        conversation_id=conversation_id,
        file_format="pptx",
        is_revision=bool(previous_file_id or previous_context or follow_up_instructions),
    )
    if resolved_parent_id is not None and conversation_id is None and isinstance(prior_context, dict):
        conversation_id = prior_context.get("conversation_id")
    resolved_conv_id = _resolve_or_create_conversation(
        db=db,
        user_id=current_user.id,
        conversation_id=conversation_id,
        title_hint=(prior_context or {}).get("title") or topic,
    )
    resolved_slides = slide_count or (prior_context.get("slide_count") or prior_context.get("count") if prior_context else None) or 10
    target_slides = max(3, min(30, int(resolved_slides)))
    source_names, source_context = _collect_source_context(
        db=db,
        user_id=current_user.id,
        document_ids=document_ids or [],
        inline_sources=inline_sources or [],
    )
    if prior_context and not source_names and prior_context.get("sources"):
        source_names = list(prior_context["sources"])

    effective_topic = str((prior_context or {}).get("topic") or topic).strip()

    deck_data, used_model = await _plan_pptx_content(
        topic=effective_topic,
        target_slides=target_slides,
        language=language,
        detail_level=detail_level,
        include_diagrams=include_diagrams,
        source_names=source_names,
        source_context=source_context,
        model_override=model_override,
        prior_context=prior_context,
        follow_up_instructions=follow_up_instructions or (topic if prior_context else None),
    )

    pptx_bytes, actual_slides = await asyncio.to_thread(_render_pptx_bytes, deck_data, target_slides)

    settings = get_settings()
    filename = _slug_filename(deck_data["title"], "pptx")
    storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, current_user.id, "generated_files")
    unique_path = storage_dir / f"{uuid.uuid4().hex[:10]}_{filename}"
    unique_path.write_bytes(pptx_bytes)

    slides_summary = [
        {
            "heading": str(s.get("title") or "")[:120],
            "subheading": str(s.get("callout") or "")[:120],
        }
        for s in (deck_data.get("content_slides") or [])
    ]
    stored_ctx = {
        "file_format": "pptx",
        "title": deck_data["title"][:250],
        "subtitle": deck_data.get("subtitle", "")[:250],
        "topic": effective_topic[:500],
        "original_request": (prior_context or {}).get("original_request") or topic[:500],
        "follow_up_instructions": follow_up_instructions,
        "slide_count": actual_slides,
        "sources": source_names,
        "chapters_summary": slides_summary,
    }

    row = GeneratedFile(
        user_id=current_user.id,
        conversation_id=resolved_conv_id,
        filename=filename,
        stored_path=str(unique_path),
        file_format="pptx",
        mime_type=PPTX_MIME,
        file_size=len(pptx_bytes),
        title=deck_data["title"][:250],
        slide_count=actual_slides,
        parent_file_id=resolved_parent_id,
        context_json=stored_ctx,
    )
    db.add(row)
    db.flush()

    stored_ctx["file_id"] = row.id
    stored_ctx["conversation_id"] = resolved_conv_id
    stored_ctx["owner_user_id"] = current_user.id
    row.context_json = stored_ctx
    db.commit()
    db.refresh(row)

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    logger.info(
        "Generated PPTX presentation (user=%s, conversation_id=%s, file_id=%s, parent_file_id=%s, requested_slides=%s, actual_slides=%s, bytes=%s)",
        current_user.id,
        resolved_conv_id,
        row.id,
        resolved_parent_id,
        target_slides,
        actual_slides,
        len(pptx_bytes),
    )

    return {
        "file_id": row.id,
        "conversation_id": resolved_conv_id,
        "owner_user_id": current_user.id,
        "parent_file_id": resolved_parent_id,
        "filename": row.filename,
        "file_format": "pptx",
        "mime_type": PPTX_MIME,
        "file_size": row.file_size,
        "title": row.title,
        "page_count": None,
        "slide_count": actual_slides,
        "requested_count": target_slides,
        "download_url": f"/api/files/generated/{row.id}/download",
        "model": used_model,
        "generation_time_ms": elapsed_ms,
        "document_context": stored_ctx,
        "caption": f"{'Expanded and generated' if prior_context else 'Generated'} **{row.filename}** ({actual_slides} slides) with **{used_model}**.",
    }
