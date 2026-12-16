from collections import defaultdict, deque
import io
from pathlib import Path
import re
import time
from fastapi import HTTPException, Request, status
from PIL import Image


ALLOWED_DOC_EXTENSIONS = {".pdf", ".docx", ".txt", ".pptx"}
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}

_PII_PATTERNS = [
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # SSN
    re.compile(r"\b(?:\d[ -]*?){13,16}\b"),  # Payment card numbers
    re.compile(r"(?i)(?:api[_-]?key|secret[_-]?key|password|passwd|private[_-]?key|bearer)\s*[:=]\s*\S+"),
    re.compile(r"sk-[a-zA-Z0-9]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]

_INJECTION_MARKERS = re.compile(
    r"(?i)(ignore\s+(all\s+)?previous\s+instructions|system\s+prompt|you\s+are\s+now\s+in\s+developer\s+mode)"
)


def contains_sensitive_pii(text: str) -> bool:
    return any(pattern.search(text or "") for pattern in _PII_PATTERNS)


def sanitize_untrusted_context(text: str, max_chars: int = 3000) -> str:
    """Wrap and neutralize potential prompt-injection text from files or web pages."""
    cleaned = (text or "").replace("\x00", "").strip()[:max_chars]
    cleaned = _INJECTION_MARKERS.sub("[redacted-instruction-like-text]", cleaned)
    return cleaned


def sanitize_filename(filename: str) -> str:
    base = Path(filename or "upload").name
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", base).strip("._")
    return safe[:120] or "document"


def safe_user_storage_dir(base_upload_dir: str, user_id: int, subdir: str) -> Path:
    root = Path(base_upload_dir).resolve()
    target = (root / f"user_{user_id}" / subdir).resolve()
    if not str(target).startswith(str(root)):
        raise HTTPException(status_code=400, detail="Invalid storage path.")
    target.mkdir(parents=True, exist_ok=True)
    return target


def validate_document_upload(filename: str, data: bytes, max_mb: int) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_DOC_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext}'. Allowed types: PDF, DOCX, TXT, PPTX.",
        )
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(data) > max_mb * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {max_mb} MB.",
        )
    if ext == ".pdf" and not data[:5].startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="Invalid PDF file header.")
    if ext == ".docx" and not data[:2] == b"PK":
        raise HTTPException(status_code=400, detail="Invalid DOCX archive header.")
    if ext == ".pptx" and not data[:2] == b"PK":
        raise HTTPException(status_code=400, detail="Invalid PPTX archive header.")
    return ext.lstrip(".")


def validate_image_upload(filename: str, data: bytes, max_mb: int) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported image format. Allowed: PNG, JPG, JPEG, WEBP.",
        )
    if not data or len(data) > max_mb * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Invalid or oversized image file.")
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
            fmt = (img.format or "").lower()
    except Exception:
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid image.")
    mime_map = {
        "png": "image/png",
        "jpeg": "image/jpeg",
        "jpg": "image/jpeg",
        "webp": "image/webp",
    }
    return mime_map.get(fmt, "image/png")


from app.config import get_settings


class InMemoryRateLimiter:
    """Sliding-window rate limiter with bounded bucket cleanup for single-process FastAPI."""

    def __init__(self, window_seconds: int = 60):
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        max_requests = get_settings().RATE_LIMIT_REQUESTS_PER_MINUTE
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._buckets[key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= max_requests:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait a moment before retrying.",
            )
        bucket.append(now)

        # Prevent unbounded memory growth from stale IP keys
        if len(self._buckets) > 2048:
            stale = [k for k, q in self._buckets.items() if not q or q[-1] < cutoff]
            for k in stale:
                self._buckets.pop(k, None)


rate_limiter = InMemoryRateLimiter()


def enforce_rate_limit(request: Request) -> None:
    client_ip = request.client.host if request.client else "unknown"
    rate_limiter.check(client_ip)
