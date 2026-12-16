from pathlib import Path
import uuid
import docx
import pymupdf
from pptx import Presentation
from sqlalchemy.orm import Session

from app.ai.embeddings import embedding_engine
from app.config import get_settings
from app.models.entities import DocumentChunk, UploadedDocument
from app.security.guards import (
    safe_user_storage_dir,
    sanitize_filename,
    validate_document_upload,
)


def extract_pages_from_file(file_path: Path, file_type: str) -> tuple[list[tuple[int | None, str]], int]:
    """Return list of (page_number_or_none, text) and total page_count."""
    if file_type == "pdf":
        pages: list[tuple[int | None, str]] = []
        with pymupdf.open(str(file_path)) as pdf:
            page_count = len(pdf)
            for idx, page in enumerate(pdf, start=1):
                txt = page.get_text("text") or ""
                if txt.strip():
                    pages.append((idx, txt.strip()))
        return pages, page_count

    if file_type == "docx":
        document = docx.Document(str(file_path))
        parts = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        joined = "\n".join(parts)
        return ([(None, joined)] if joined else []), 0

    if file_type == "pptx":
        prs = Presentation(str(file_path))
        slides_out: list[tuple[int | None, str]] = []
        total_slides = len(prs.slides)
        for slide_idx, slide in enumerate(prs.slides, start=1):
            parts = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    txt = shape.text_frame.text.strip()
                    if txt:
                        parts.append(txt)
                if shape.has_table:
                    for row in shape.table.rows:
                        row_txt = " | ".join(c.text.strip() for c in row.cells if c.text.strip())
                        if row_txt:
                            parts.append(row_txt)
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    parts.append(f"Notes: {notes}")
            joined = "\n".join(parts).strip()
            if joined:
                slides_out.append((slide_idx, joined))
        return slides_out, total_slides

    # TXT
    try:
        text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = file_path.read_text(encoding="latin-1", errors="ignore")
    return ([(None, text.strip())] if text.strip() else []), 0


def chunk_pages(
    pages: list[tuple[int | None, str]],
    chunk_size: int = 900,
    overlap: int = 150,
) -> list[dict]:
    chunks = []
    idx = 0
    for page_num, text in pages:
        cleaned = " ".join(text.split())
        if not cleaned:
            continue
        start = 0
        while start < len(cleaned):
            end = min(len(cleaned), start + chunk_size)
            piece = cleaned[start:end].strip()
            if piece:
                chunks.append(
                    {
                        "chunk_index": idx,
                        "page_number": page_num,
                        "content": piece,
                    }
                )
                idx += 1
            if end >= len(cleaned):
                break
            start = max(start + 1, end - overlap)
    return chunks


def process_and_store_document(
    db: Session,
    user_id: int,
    original_filename: str,
    raw_bytes: bytes,
) -> UploadedDocument:
    settings = get_settings()
    file_type = validate_document_upload(
        original_filename,
        raw_bytes,
        settings.MAX_UPLOAD_SIZE_MB,
    )
    safe_name = sanitize_filename(original_filename)
    storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, user_id, "docs")
    unique_name = f"{uuid.uuid4().hex}_{safe_name}"
    stored_path = storage_dir / unique_name
    stored_path.write_bytes(raw_bytes)

    pages, page_count = extract_pages_from_file(stored_path, file_type)
    chunk_items = chunk_pages(pages)
    embeddings = embedding_engine.embed_texts([c["content"] for c in chunk_items])

    doc = UploadedDocument(
        user_id=user_id,
        filename=safe_name,
        stored_path=str(stored_path),
        file_type=file_type,
        file_size=len(raw_bytes),
        page_count=page_count,
        chunk_count=len(chunk_items),
    )
    db.add(doc)
    db.flush()

    for c, emb in zip(chunk_items, embeddings):
        db.add(
            DocumentChunk(
                document_id=doc.id,
                user_id=user_id,
                chunk_index=c["chunk_index"],
                page_number=c["page_number"],
                content=c["content"],
                embedding_json=emb,
            )
        )

    db.commit()
    db.refresh(doc)
    return doc


def retrieve_relevant_chunks(
    db: Session,
    user_id: int,
    query: str,
    document_ids: list[int] | None = None,
    top_k: int = 5,
) -> list[dict]:
    if not document_ids:
        return []
    docs = (
        db.query(UploadedDocument)
        .filter(
            UploadedDocument.user_id == user_id,
            UploadedDocument.id.in_(document_ids),
        )
        .all()
    )
    if not docs:
        return []
    doc_name_map = {d.id: d.filename for d in docs}
    allowed_ids = list(doc_name_map.keys())

    chunks = (
        db.query(DocumentChunk)
        .filter(
            DocumentChunk.user_id == user_id,
            DocumentChunk.document_id.in_(allowed_ids),
        )
        .all()
    )
    scored = embedding_engine.search_chunks(query, chunks, top_k=top_k)
    results = []
    for chunk, score in scored:
        results.append(
            {
                "document_id": chunk.document_id,
                "filename": doc_name_map.get(chunk.document_id, "document"),
                "page_number": chunk.page_number,
                "chunk_index": chunk.chunk_index,
                "content": chunk.content,
                "score": round(score, 4),
            }
        )
    return results
