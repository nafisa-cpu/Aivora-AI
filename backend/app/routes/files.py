import asyncio
import time
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.entities import GeneratedFile, User
from app.schemas.api_schemas import FileGenerateRequest, GeneratedFileOut
from app.security.auth import get_current_user
from app.security.guards import enforce_rate_limit
from app.services.file_generation import (
    FileGenerationError,
    generate_pdf_file,
    generate_pptx_file,
)

router = APIRouter(
    prefix="/files",
    tags=["Generated Files"],
    dependencies=[Depends(enforce_rate_limit)],
)

# Short-lived per-user request_id deduplication so accidental double-clicks never create duplicate files
_INFLIGHT_REQUESTS: dict[tuple[int, str], asyncio.Task] = {}
_COMPLETED_REQUESTS: dict[tuple[int, str], tuple[float, dict]] = {}


async def _run_deduped(user_id: int, request_id: str | None, coro_fn):
    req_key = (user_id, request_id.strip()) if request_id and request_id.strip() else None
    if req_key:
        now = time.monotonic()
        expired = [k for k, (ts, _) in _COMPLETED_REQUESTS.items() if now - ts > 60]
        for k in expired:
            _COMPLETED_REQUESTS.pop(k, None)
        if req_key in _COMPLETED_REQUESTS:
            return _COMPLETED_REQUESTS[req_key][1]
        if req_key in _INFLIGHT_REQUESTS:
            return await _INFLIGHT_REQUESTS[req_key]

    task = asyncio.create_task(coro_fn())
    if req_key:
        _INFLIGHT_REQUESTS[req_key] = task
    try:
        res = await task
        if req_key:
            _COMPLETED_REQUESTS[req_key] = (time.monotonic(), res)
        return res
    finally:
        if req_key and _INFLIGHT_REQUESTS.get(req_key) is task:
            _INFLIGHT_REQUESTS.pop(req_key, None)


@router.post("/generate-pdf")
async def create_pdf_document(
    payload: FileGenerateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return await _run_deduped(
            current_user.id,
            payload.request_id,
            lambda: generate_pdf_file(
                topic=payload.topic,
                current_user=current_user,
                db=db,
                page_count=payload.page_count,
                language=payload.language,
                detail_level=payload.detail_level,
                document_ids=payload.document_ids,
                inline_sources=payload.inline_sources,
                include_diagrams=payload.include_diagrams,
                include_tables=payload.include_tables,
                previous_file_id=payload.previous_file_id,
                conversation_id=payload.conversation_id,
                follow_up_instructions=payload.follow_up_instructions,
                previous_context=payload.previous_context,
                model_override=payload.model,
            ),
        )
    except FileGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.post("/generate-pptx")
async def create_pptx_presentation(
    payload: FileGenerateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return await _run_deduped(
            current_user.id,
            payload.request_id,
            lambda: generate_pptx_file(
                topic=payload.topic,
                current_user=current_user,
                db=db,
                slide_count=payload.slide_count,
                language=payload.language,
                detail_level=payload.detail_level,
                document_ids=payload.document_ids,
                inline_sources=payload.inline_sources,
                include_diagrams=payload.include_diagrams,
                previous_file_id=payload.previous_file_id,
                conversation_id=payload.conversation_id,
                follow_up_instructions=payload.follow_up_instructions,
                previous_context=payload.previous_context,
                model_override=payload.model,
            ),
        )
    except FileGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/generated")
def list_generated_files(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.user_id == current_user.id)
        .order_by(GeneratedFile.created_at.desc())
        .all()
    )
    return {"items": [GeneratedFileOut.model_validate(r) for r in rows]}


@router.get("/generated/{file_id}")
def get_generated_file_metadata(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.id == file_id, GeneratedFile.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Generated file not found.")
    return GeneratedFileOut.model_validate(row)


@router.get("/generated/{file_id}/download")
def download_generated_file(
    file_id: int,
    inline: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.id == file_id, GeneratedFile.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Generated file not found.")
    path = Path(row.stored_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Generated file is missing on disk.")
    disposition = "inline" if inline else "attachment"
    return FileResponse(
        path=str(path),
        media_type=row.mime_type,
        filename=row.filename,
        headers={"Content-Disposition": f'{disposition}; filename="{row.filename}"'},
    )


@router.delete("/generated/{file_id}")
def delete_generated_file(
    file_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = (
        db.query(GeneratedFile)
        .filter(GeneratedFile.id == file_id, GeneratedFile.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Generated file not found.")
    path = Path(row.stored_path)
    if path.exists():
        path.unlink(missing_ok=True)
    db.delete(row)
    db.commit()
    return {"message": "Generated file deleted."}
