from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.ai.base_provider import ProviderError
from app.ai.provider_manager import get_active_provider
from app.models.entities import User
from app.security.auth import get_current_user
from app.security.guards import enforce_rate_limit

router = APIRouter(
    prefix="/voice",
    tags=["Voice"],
    dependencies=[Depends(enforce_rate_limit)],
)

MAX_AUDIO_UPLOAD_BYTES = 15 * 1024 * 1024


@router.post("/transcribe")
async def transcribe_voice_recording(
    audio: UploadFile = File(...),
    language: str = Form(default="auto"),
    current_user: User = Depends(get_current_user),
):
    del current_user  # Auth dependency verifies active session
    raw_bytes = await audio.read()
    if not raw_bytes or len(raw_bytes) < 64:
        raise HTTPException(
            status_code=400,
            detail="Recorded audio is empty. Please allow microphone access and speak before stopping.",
        )
    if len(raw_bytes) > MAX_AUDIO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Audio recording exceeds the 15 MB size limit.",
        )

    mime_type = (audio.content_type or "").strip()
    filename = audio.filename or "recording.webm"
    try:
        provider = get_active_provider()
        if not hasattr(provider, "transcribe_audio"):
            raise HTTPException(
                status_code=501,
                detail="Active AI provider does not support audio transcription.",
            )
        return await provider.transcribe_audio(
            audio_bytes=raw_bytes,
            mime_type=mime_type,
            language=(language or "auto").strip(),
            filename=filename,
        )
    except ProviderError as exc:
        msg = str(exc)
        status_code = 422 if "No speech was detected" in msg else (400 if "Unsupported audio" in msg or "empty" in msg.lower() else 503)
        raise HTTPException(status_code=status_code, detail=msg)
