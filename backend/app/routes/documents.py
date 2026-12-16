from pathlib import Path
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.ai.adapter import ModelAdapterError, get_model_adapter
from app.ai.provider_manager import get_active_provider, get_effective_default_model
from app.ai.prompts import build_system_prompt
from app.config import get_settings
from app.database.session import get_db
from app.models.entities import DocumentChunk, UploadedDocument, User, UserSettings
from app.schemas.api_schemas import (
    DocumentAnalyzeRequest,
    DocumentCompareRequest,
    DocumentOut,
)
from app.security.auth import get_current_user
from app.security.guards import enforce_rate_limit
from app.services.documents import process_and_store_document, retrieve_relevant_chunks

router = APIRouter(
    prefix="/documents",
    tags=["Documents"],
    dependencies=[Depends(enforce_rate_limit)],
)


@router.get("")
def list_documents(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    docs = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.user_id == current_user.id)
        .order_by(UploadedDocument.created_at.desc())
        .all()
    )
    return {"items": [DocumentOut.model_validate(d) for d in docs]}


@router.post("/upload", response_model=DocumentOut)
async def upload_document(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data = await file.read()
    doc = process_and_store_document(
        db=db,
        user_id=current_user.id,
        original_filename=file.filename or "document.txt",
        raw_bytes=data,
    )
    return doc


@router.delete("/{document_id}")
def delete_document(
    document_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = (
        db.query(UploadedDocument)
        .filter(
            UploadedDocument.id == document_id,
            UploadedDocument.user_id == current_user.id,
        )
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    path = Path(doc.stored_path)
    if path.exists():
        path.unlink(missing_ok=True)

    db.delete(doc)
    db.commit()
    return {"message": "Document deleted."}


@router.post("/analyze")
async def analyze_document(
    payload: DocumentAnalyzeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = (
        db.query(UploadedDocument)
        .filter(
            UploadedDocument.id == payload.document_id,
            UploadedDocument.user_id == current_user.id,
        )
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    settings_cfg = get_settings()
    user_settings = db.query(UserSettings).filter(UserSettings.user_id == current_user.id).first()
    model_name = (
        payload.model
        or (get_effective_default_model(payload.provider) if payload.provider else None)
        or (user_settings.preferred_model if user_settings else get_effective_default_model())
    )

    if payload.mode == "explain_paragraph":
        if not payload.paragraph or not payload.paragraph.strip():
            raise HTTPException(status_code=400, detail="Please provide a paragraph to explain.")
        rag_chunks = retrieve_relevant_chunks(
            db, current_user.id, payload.paragraph, [doc.id], top_k=3
        )
        task_prompt = (
            f"Explain the following paragraph from '{doc.filename}' in clear, plain language without inventing facts outside the document:\n\n"
            f"{payload.paragraph.strip()}"
        )
    else:
        chunks = (
            db.query(DocumentChunk)
            .filter(DocumentChunk.document_id == doc.id, DocumentChunk.user_id == current_user.id)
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
        if payload.mode == "summarize":
            task_prompt = f"Provide a structured, accurate summary of '{doc.filename}' citing page numbers where available. Do not invent facts missing from the text."
        else:
            task_prompt = f"Extract the key bullet points and main takeaways from '{doc.filename}', citing page numbers where available."

    system_prompt = build_system_prompt(rag_chunks=rag_chunks)
    adapter = get_active_provider(payload.provider) if payload.provider else get_model_adapter()
    try:
        answer = await adapter.chat_once(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": task_prompt},
            ],
        )
    except ModelAdapterError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    citations = [
        {
            "document_id": c["document_id"],
            "filename": c["filename"],
            "page_number": c["page_number"],
            "excerpt": c["content"][:200],
        }
        for c in rag_chunks
    ]
    return {"answer": answer, "citations": citations}


@router.post("/compare")
async def compare_documents(
    payload: DocumentCompareRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    docs = (
        db.query(UploadedDocument)
        .filter(
            UploadedDocument.user_id == current_user.id,
            UploadedDocument.id.in_(payload.document_ids),
        )
        .all()
    )
    if len(docs) < 2:
        raise HTTPException(status_code=400, detail="Select at least 2 valid documents to compare.")

    settings_cfg = get_settings()
    user_settings = db.query(UserSettings).filter(UserSettings.user_id == current_user.id).first()
    model_name = (
        payload.model
        or (get_effective_default_model(payload.provider) if payload.provider else None)
        or (user_settings.preferred_model if user_settings else get_effective_default_model())
    )

    rag_chunks = []
    for doc in docs:
        chunks = (
            db.query(DocumentChunk)
            .filter(DocumentChunk.document_id == doc.id, DocumentChunk.user_id == current_user.id)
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
    system_prompt = build_system_prompt(rag_chunks=rag_chunks)
    adapter = get_active_provider(payload.provider) if payload.provider else get_model_adapter()
    try:
        answer = await adapter.chat_once(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": f"Compare and contrast the following uploaded documents ({doc_names}): highlight similarities, differences, and cite filenames and page numbers where available. Do not invent information not present in the excerpts.",
                },
            ],
        )
    except ModelAdapterError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    citations = [
        {
            "document_id": c["document_id"],
            "filename": c["filename"],
            "page_number": c["page_number"],
            "excerpt": c["content"][:200],
        }
        for c in rag_chunks
    ]
    return {"answer": answer, "citations": citations}
