"""User-isolated document RAG, analysis, image upload/gen/edit, generated files, and voice STT."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Optional
import uuid

import pymupdf
from sqlalchemy.orm import Session

from app.ai.provider_manager import get_active_provider, get_effective_default_model
from app.ai.prompts import build_system_prompt
from app.config import get_settings
from app.models.entities import (
    DocumentChunk,
    GeneratedFile,
    UploadedDocument,
    UploadedImage,
    User,
)
from app.security.guards import safe_user_storage_dir, sanitize_filename, validate_image_upload
from app.services.documents import process_and_store_document, retrieve_relevant_chunks
from app.services.image_generation import (
    ImageGenerationError,
    edit_image_with_cloudflare,
    generate_image_with_cloudflare,
    has_valid_cloudflare_credentials,
)
from core.async_bridge import run_async
from core.bootstrap import ensure_cloudflare_credentials_loaded
from services.object_storage import (
    delete_persistent_object,
    load_persistent_object,
    save_persistent_object,
)


def serialize_document(doc: UploadedDocument) -> dict[str, Any]:
    return {
        "id": doc.id,
        "user_id": doc.user_id,
        "filename": doc.filename,
        "file_type": doc.file_type,
        "file_size": doc.file_size,
        "page_count": doc.page_count,
        "chunk_count": doc.chunk_count,
        "created_at": doc.created_at,
    }


def list_user_documents(db: Session, user_id: int) -> list[dict[str, Any]]:
    rows = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.user_id == user_id)
        .order_by(UploadedDocument.created_at.desc(), UploadedDocument.id.desc())
        .all()
    )
    return [serialize_document(r) for r in rows]


def upload_user_document(
    db: Session,
    user_id: int,
    filename: str,
    raw_bytes: bytes,
) -> dict[str, Any]:
    doc = process_and_store_document(
        db=db,
        user_id=user_id,
        original_filename=filename or "document.txt",
        raw_bytes=raw_bytes,
    )
    mime_map = {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "txt": "text/plain",
    }
    save_persistent_object(
        db,
        user_id=user_id,
        resource_type="document",
        resource_id=doc.id,
        filename=doc.filename,
        mime_type=mime_map.get(doc.file_type, "application/octet-stream"),
        raw_bytes=raw_bytes,
    )
    return serialize_document(doc)


def get_user_document_bytes(
    db: Session,
    user_id: int,
    document_id: int,
) -> Optional[tuple[bytes, str, str]]:
    doc = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.id == document_id, UploadedDocument.user_id == user_id)
        .first()
    )
    if doc is None:
        return None
    p = Path(doc.stored_path)
    if p.exists():
        return p.read_bytes(), doc.file_type, doc.filename
    restored = load_persistent_object(
        db,
        user_id=user_id,
        resource_type="document",
        resource_id=doc.id,
        restore_disk_path=doc.stored_path,
    )
    if restored is not None:
        return restored, doc.file_type, doc.filename
    return None


def delete_user_document(db: Session, user_id: int, document_id: int) -> bool:
    doc = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.id == document_id, UploadedDocument.user_id == user_id)
        .first()
    )
    if doc is None:
        return False
    p = Path(doc.stored_path)
    if p.exists():
        p.unlink(missing_ok=True)
    delete_persistent_object(db, user_id=user_id, resource_type="document", resource_id=document_id)
    db.delete(doc)
    db.commit()
    return True


def analyze_user_document(
    db: Session,
    *,
    user_id: int,
    document_id: int,
    mode: str = "summarize",
    paragraph: str = "",
    model_name: Optional[str] = None,
) -> dict[str, Any]:
    doc = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.id == document_id, UploadedDocument.user_id == user_id)
        .first()
    )
    if doc is None:
        raise ValueError("Document not found.")

    if mode == "explain_paragraph":
        cleaned_para = (paragraph or "").strip()
        if not cleaned_para:
            raise ValueError("Please provide a paragraph to explain.")
        rag_chunks = retrieve_relevant_chunks(db, user_id, cleaned_para, [doc.id], top_k=3)
        task_prompt = (
            f"Explain the following paragraph from '{doc.filename}' in clear, plain language without inventing facts outside the document:\n\n"
            f"{cleaned_para}"
        )
    else:
        chunks = (
            db.query(DocumentChunk)
            .filter(DocumentChunk.document_id == doc.id, DocumentChunk.user_id == user_id)
            .order_by(DocumentChunk.chunk_index.asc())
            .limit(8)
            .all()
        )
        rag_chunks = [
            {
                "document_id": doc.id,
                "filename": doc.filename,
                "page_number": c.page_number,
                "content": c.content,
            }
            for c in chunks
        ]
        if mode == "key_points":
            task_prompt = f"Extract the key bullet points and main takeaways from '{doc.filename}', citing page numbers where available."
        else:
            task_prompt = f"Provide a structured, accurate summary of '{doc.filename}' citing page numbers where available. Do not invent facts missing from the text."

    target_model = (model_name or get_effective_default_model()).strip()
    sys_prompt = build_system_prompt(rag_chunks=rag_chunks)
    provider = get_active_provider("gemini")
    answer = run_async(
        provider.chat_once(
            model=target_model,
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": task_prompt},
            ],
        ),
        timeout=60.0,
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
    return {"answer": answer, "citations": citations}


def compare_user_documents(
    db: Session,
    *,
    user_id: int,
    document_ids: list[int],
    model_name: Optional[str] = None,
) -> dict[str, Any]:
    docs = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.user_id == user_id, UploadedDocument.id.in_(document_ids))
        .all()
    )
    if len(docs) < 2:
        raise ValueError("Select at least 2 valid documents to compare.")

    rag_chunks = []
    for doc in docs:
        chunks = (
            db.query(DocumentChunk)
            .filter(DocumentChunk.document_id == doc.id, DocumentChunk.user_id == user_id)
            .order_by(DocumentChunk.chunk_index.asc())
            .limit(4)
            .all()
        )
        for c in chunks:
            rag_chunks.append(
                {
                    "document_id": doc.id,
                    "filename": doc.filename,
                    "page_number": c.page_number,
                    "content": c.content,
                }
            )

    doc_names = ", ".join(d.filename for d in docs)
    target_model = (model_name or get_effective_default_model()).strip()
    sys_prompt = build_system_prompt(rag_chunks=rag_chunks)
    provider = get_active_provider("gemini")
    answer = run_async(
        provider.chat_once(
            model=target_model,
            messages=[
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": (
                        f"Compare and contrast the following uploaded documents ({doc_names}): "
                        "highlight similarities, differences, and cite filenames and page numbers where available. "
                        "Do not invent information not present in the excerpts."
                    ),
                },
            ],
        ),
        timeout=60.0,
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
    return {"answer": answer, "citations": citations}


def save_uploaded_image(
    db: Session,
    user_id: int,
    filename: str,
    raw_bytes: bytes,
) -> dict[str, Any]:
    settings = get_settings()
    mime_type = validate_image_upload(filename or "image.png", raw_bytes, settings.MAX_UPLOAD_SIZE_MB)
    safe_name = sanitize_filename(filename or "image.png")
    storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, user_id, "images")
    stored_path = storage_dir / f"{uuid.uuid4().hex}_{safe_name}"
    stored_path.write_bytes(raw_bytes)

    row = UploadedImage(
        user_id=user_id,
        filename=safe_name,
        stored_path=str(stored_path),
        mime_type=mime_type,
        file_size=len(raw_bytes),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    save_persistent_object(
        db,
        user_id=user_id,
        resource_type="image",
        resource_id=row.id,
        filename=row.filename,
        mime_type=row.mime_type,
        raw_bytes=raw_bytes,
    )
    return {
        "id": row.id,
        "filename": row.filename,
        "mime_type": row.mime_type,
        "file_size": row.file_size,
    }


def get_user_image_bytes(
    db: Session,
    user_id: int,
    image_id: int,
) -> Optional[tuple[bytes, str, str]]:
    row = (
        db.query(UploadedImage)
        .filter(UploadedImage.id == image_id, UploadedImage.user_id == user_id)
        .first()
    )
    if row is None:
        return None
    p = Path(row.stored_path)
    if p.exists():
        return p.read_bytes(), row.mime_type, row.filename
    restored = load_persistent_object(
        db,
        user_id=user_id,
        resource_type="image",
        resource_id=row.id,
        restore_disk_path=row.stored_path,
    )
    if restored is not None:
        return restored, row.mime_type, row.filename
    return None


def get_user_image_base64(db: Session, user_id: int, image_id: int) -> Optional[str]:
    res = get_user_image_bytes(db, user_id, image_id)
    if res is None:
        return None
    raw, _mime, _fn = res
    return base64.b64encode(raw).decode("ascii")


def _persist_generated_image_blob(db: Session, user_id: int, img_res: dict[str, Any]) -> dict[str, Any]:
    img_id = img_res.get("image_id")
    if isinstance(img_id, int):
        row = (
            db.query(UploadedImage)
            .filter(UploadedImage.id == img_id, UploadedImage.user_id == user_id)
            .first()
        )
        if row is not None and Path(row.stored_path).exists():
            save_persistent_object(
                db,
                user_id=user_id,
                resource_type="image",
                resource_id=row.id,
                filename=row.filename,
                mime_type=row.mime_type,
                raw_bytes=Path(row.stored_path).read_bytes(),
            )
    return img_res


def _format_cloudflare_missing_message(diag: dict[str, Any], *, is_edit: bool = False) -> str:
    id_state = "Configured" if diag.get("cloudflare_account_id_configured") else "Missing"
    tok_state = "Configured" if diag.get("cloudflare_api_token_configured") else "Missing"
    source = diag.get("secrets_source", "env_or_local_dotenv")
    action = "image editing" if is_edit else "image generation"
    return (
        f"Cloudflare Workers AI credentials are not configured for {action} "
        f"(CLOUDFLARE_ACCOUNT_ID: {id_state}, CLOUDFLARE_API_TOKEN: {tok_state}; source: {source}). "
        "Add both keys in Streamlit Community Cloud -> App settings -> Secrets "
        "(or streamlit_app/.streamlit/secrets.toml locally) and save."
    )


def _normalize_cloudflare_error(exc: ImageGenerationError, diag: dict[str, Any], *, is_edit: bool = False) -> ImageGenerationError:
    msg = str(exc)
    if "not configured" in msg.lower():
        return ImageGenerationError(
            _format_cloudflare_missing_message(diag, is_edit=is_edit),
            status_code=getattr(exc, "status_code", 503),
        )
    if "backend/.env" in msg or "restart the backend" in msg.lower():
        id_state = "Configured" if diag.get("cloudflare_account_id_configured") else "Missing"
        tok_state = "Configured" if diag.get("cloudflare_api_token_configured") else "Missing"
        return ImageGenerationError(
            "Cloudflare API authentication failed "
            f"(CLOUDFLARE_ACCOUNT_ID: {id_state}, CLOUDFLARE_API_TOKEN: {tok_state}). "
            "Verify both credentials in Streamlit Community Cloud -> App settings -> Secrets "
            "(or streamlit_app/.streamlit/secrets.toml locally).",
            status_code=getattr(exc, "status_code", 503),
        )
    return exc


def run_image_generation(
    db: Session,
    user_id: int,
    prompt: str,
    model: Optional[str] = None,
) -> dict[str, Any]:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise ValueError("Authenticated user not found.")
    diag = ensure_cloudflare_credentials_loaded()
    if not (diag.get("cloudflare_configured") and has_valid_cloudflare_credentials()):
        raise ImageGenerationError(_format_cloudflare_missing_message(diag, is_edit=False), status_code=503)
    try:
        res = run_async(
            generate_image_with_cloudflare(prompt=prompt, current_user=user, db=db, requested_model=model),
            timeout=90.0,
        )
    except ImageGenerationError as exc:
        raise _normalize_cloudflare_error(exc, diag, is_edit=False) from exc
    return _persist_generated_image_blob(db, user_id, res)


def run_image_editing(
    db: Session,
    user_id: int,
    prompt: str,
    *,
    source_image_id: int,
    model: Optional[str] = None,
) -> dict[str, Any]:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise ValueError("Authenticated user not found.")
    img_data = get_user_image_bytes(db, user_id, source_image_id)
    if img_data is None:
        raise ValueError("Source image not found or belongs to another account.")
    raw_bytes, mime_type, _fn = img_data
    diag = ensure_cloudflare_credentials_loaded()
    if not (diag.get("cloudflare_configured") and has_valid_cloudflare_credentials()):
        raise ImageGenerationError(_format_cloudflare_missing_message(diag, is_edit=True), status_code=503)
    try:
        res = run_async(
            edit_image_with_cloudflare(
                prompt=prompt,
                source_bytes=raw_bytes,
                source_mime=mime_type,
                current_user=user,
                db=db,
                source_image_id=source_image_id,
                requested_model=model,
            ),
            timeout=90.0,
        )
    except ImageGenerationError as exc:
        raise _normalize_cloudflare_error(exc, diag, is_edit=True) from exc
    return _persist_generated_image_blob(db, user_id, res)


def get_user_generated_file_bytes(
    db: Session,
    user_id: int,
    file_id: int,
) -> Optional[tuple[bytes, str, str]]:
    row = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.id == file_id, GeneratedFile.user_id == user_id)
        .first()
    )
    if row is None:
        return None
    p = Path(row.stored_path)
    if p.exists():
        return p.read_bytes(), row.filename, row.mime_type
    restored = load_persistent_object(
        db,
        user_id=user_id,
        resource_type="generated_file",
        resource_id=row.id,
        restore_disk_path=row.stored_path,
    )
    if restored is not None:
        return restored, row.filename, row.mime_type
    return None


def render_pdf_preview_pngs(pdf_bytes: bytes, max_pages: int = 3) -> list[bytes]:
    if not pdf_bytes:
        return []
    images: list[bytes] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for idx, page in enumerate(doc):
            if idx >= max_pages:
                break
            pix = page.get_pixmap(dpi=115)
            images.append(pix.tobytes("png"))
    return images


def transcribe_voice_bytes(
    *,
    audio_bytes: bytes,
    mime_type: str = "audio/wav",
    language: str = "auto",
    filename: str = "recording.wav",
    model_name: Optional[str] = None,
) -> dict[str, Any]:
    provider = get_active_provider("gemini")
    return run_async(
        provider.transcribe_audio(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            language=language or "auto",
            filename=filename,
            model=model_name,
        ),
        timeout=60.0,
    )
