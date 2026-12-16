import uuid
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.session import get_db
from app.models.entities import UploadedImage, User
from app.schemas.api_schemas import ImageGenerateRequest
from app.security.auth import get_current_user
from app.security.guards import (
    enforce_rate_limit,
    safe_user_storage_dir,
    sanitize_filename,
    validate_image_upload,
)
from app.services.image_generation import (
    ImageGenerationError,
    edit_image_with_cloudflare,
    generate_image_with_cloudflare,
)

router = APIRouter(
    prefix="/images",
    tags=["Images"],
    dependencies=[Depends(enforce_rate_limit)],
)


@router.post("/upload")
async def upload_image(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    data = await file.read()
    mime_type = validate_image_upload(
        file.filename or "image.png",
        data,
        settings.MAX_UPLOAD_SIZE_MB,
    )
    safe_name = sanitize_filename(file.filename or "image.png")
    storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, current_user.id, "images")
    stored_path = storage_dir / f"{uuid.uuid4().hex}_{safe_name}"
    stored_path.write_bytes(data)

    row = UploadedImage(
        user_id=current_user.id,
        filename=safe_name,
        stored_path=str(stored_path),
        mime_type=mime_type,
        file_size=len(data),
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    return {
        "id": row.id,
        "filename": row.filename,
        "mime_type": row.mime_type,
        "file_size": row.file_size,
    }


@router.post("/generate")
async def generate_image(
    payload: ImageGenerateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return await generate_image_with_cloudflare(
            prompt=payload.prompt,
            current_user=current_user,
            db=db,
            requested_model=payload.model,
        )
    except ImageGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.post("/edit")
async def edit_image(
    prompt: str = Form(...),
    image: Optional[UploadFile] = File(default=None),
    source_image_id: Optional[int] = Form(default=None),
    model: Optional[str] = Form(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cleaned_prompt = (prompt or "").strip()
    if len(cleaned_prompt) < 2 or len(cleaned_prompt) > 2000:
        raise HTTPException(
            status_code=400,
            detail="Editing prompt must be between 2 and 2000 characters.",
        )

    settings = get_settings()
    source_bytes: Optional[bytes] = None
    source_mime = "image/png"
    resolved_source_id: Optional[int] = None

    if image is not None:
        raw_upload = await image.read()
        source_mime = validate_image_upload(
            image.filename or "source.png",
            raw_upload,
            settings.MAX_UPLOAD_SIZE_MB,
        )
        safe_name = sanitize_filename(image.filename or "source.png")
        storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, current_user.id, "images")
        stored_path = storage_dir / f"{uuid.uuid4().hex}_{safe_name}"
        stored_path.write_bytes(raw_upload)

        source_row = UploadedImage(
            user_id=current_user.id,
            filename=safe_name,
            stored_path=str(stored_path),
            mime_type=source_mime,
            file_size=len(raw_upload),
        )
        db.add(source_row)
        db.commit()
        db.refresh(source_row)
        source_bytes = raw_upload
        resolved_source_id = source_row.id
    elif source_image_id is not None:
        source_row = (
            db.query(UploadedImage)
            .filter(
                UploadedImage.id == source_image_id,
                UploadedImage.user_id == current_user.id,
            )
            .first()
        )
        if not source_row:
            raise HTTPException(
                status_code=404,
                detail="Source image not found or access denied.",
            )
        src_path = Path(source_row.stored_path)
        if not src_path.exists():
            raise HTTPException(
                status_code=404,
                detail="Source image file is missing on disk.",
            )
        source_bytes = src_path.read_bytes()
        source_mime = source_row.mime_type or "image/png"
        resolved_source_id = source_row.id
    else:
        raise HTTPException(
            status_code=400,
            detail="Attach an image file or provide source_image_id to edit.",
        )

    try:
        return await edit_image_with_cloudflare(
            prompt=cleaned_prompt,
            source_bytes=source_bytes,
            source_mime=source_mime,
            current_user=current_user,
            db=db,
            source_image_id=resolved_source_id,
            requested_model=model,
        )
    except ImageGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/generated/{image_id}")
def get_generated_image(
    image_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = (
        db.query(UploadedImage)
        .filter(UploadedImage.id == image_id, UploadedImage.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Generated image not found.")
    file_path = Path(row.stored_path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Generated image file is missing on disk.")
    return FileResponse(
        path=str(file_path),
        media_type=row.mime_type or "image/png",
        filename=row.filename,
    )
