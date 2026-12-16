import base64
import io
import logging
import re
import threading
import time
import uuid
from typing import Optional
import httpx
from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.entities import UploadedImage, User
from app.security.guards import safe_user_storage_dir

logger = logging.getLogger("aivora.images")

MAX_GENERATED_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB safety ceiling

_PLACEHOLDER_VALUES = {
    "",
    "your_key_here",
    "your_cloudflare_account_id",
    "your_cloudflare_api_token",
    "changeme",
    "replace_me",
}

_MIME_TO_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
}

_HTTP_LOCK = threading.Lock()
_HTTP_CLIENT: Optional[httpx.AsyncClient] = None
_HTTP_CLIENT_TIMEOUT: Optional[int] = None

_SAFE_TYPO_MAP = {
    "pictre": "picture",
    "picutre": "picture",
    "picure": "picture",
    "imag": "image",
    "imge": "image",
    "imgee": "image",
    "phot": "photo",
    "phoot": "photo",
    "futurstic": "futuristic",
    "futuritsic": "futuristic",
    "beutiful": "beautiful",
    "beautful": "beautiful",
    "landscap": "landscape",
    "lanscape": "landscape",
    "pupy": "puppy",
    "flowr": "flower",
    "gardan": "garden",
    "gardn": "garden",
    "carton": "cartoon",
    "giner": "ginger",
    "kittn": "kitten",
}

_WRAPPER_PREFIX_RE = re.compile(
    r"^(?:(?:hey|hi|hello)[\s,]+)?(?:aivora[\s,:-]+)?(?:please\s+|can\s+(?:you|i)\s+|could\s+(?:you|i)\s+|would\s+you\s+|will\s+you\s+|can\s+i\s+(?:have|get)\s+|could\s+i\s+(?:have|get)\s+|i\s+want\s+(?:you\s+to\s+|to\s+)?|i\s+need\s+(?:you\s+to\s+|to\s+)?|i(?:'d|\s+would)\s+like\s+(?:you\s+to\s+|to\s+)?|help\s+me\s+|let'?s\s+)*",
    re.IGNORECASE,
)

_ACTION_CONTAINER_PREFIX_RE = re.compile(
    r"^(?:(?:generate|create|make|draw|paint|render|sketch|design|produce|illustrate|visualize|give\s+me|show\s+me|send\s+me|get\s+me|find\s+me|bring\s+me|build)\s+)?(?:(?:a|an|the|me\s+a|me\s+an|some|new|one)\s+)?(?:(?:image|images|picture|pictures|pic|pics|photo|photos|photograph|photographs)\s+of\s+(?:(?:a|an|the)\s+)?)?",
    re.IGNORECASE,
)

_LEADING_ARTICLE_RE = re.compile(r"^(?:a|an|the|some|me\s+a|me\s+an)\s+", re.IGNORECASE)
_TRAILING_GENERIC_CONTAINER_RE = re.compile(
    r"\s+(?:image|images|picture|pictures|pic|pics|photo|photos|photograph|photographs)[.!?]*$",
    re.IGNORECASE,
)

_MODERATION_KEYWORDS = (
    "nsfw",
    "safety",
    "moderation",
    "inappropriate",
    "explicit",
    "nudity",
    "nude",
    "adult",
    "sexual",
    "violence",
    "violent",
    "harassment",
    "self-harm",
    "harmful",
    "content policy",
    "prohibited",
    "flagged",
    "blocked",
)


_EDIT_PRESERVATION_SUFFIX = (
    "Preserve the original subject's appearance, surroundings, lighting, and overall style unless explicitly asked to change them."
)
_ALREADY_PRESERVE_RE = re.compile(r"\b(?:preserve|keep|maintain|retain|same)\b", re.IGNORECASE)


def prepare_safe_edit_prompt(raw_prompt: str) -> str:
    """
    Normalize conversational prefixes and harmless typos for image-to-image editing
    while keeping specific edit instructions intact and encouraging reference fidelity.
    """
    cleaned = re.sub(r"\s+", " ", (raw_prompt or "")).strip().rstrip("?! ")
    if not cleaned:
        return ""

    def _fix_word(match: re.Match) -> str:
        word = match.group(0)
        fixed = _SAFE_TYPO_MAP.get(word.lower())
        return fixed if fixed else word

    normalized = re.sub(r"[A-Za-z]+", _fix_word, cleaned)
    normalized = _WRAPPER_PREFIX_RE.sub("", normalized).strip() or cleaned
    if not _ALREADY_PRESERVE_RE.search(normalized):
        return f"{normalized.rstrip('.')} . {_EDIT_PRESERVATION_SUFFIX}".replace(" . ", ". ")[:600]
    return normalized[:600]


def prepare_input_image_for_edit(
    raw_bytes: bytes, mime_type: str = "image/jpeg", max_dim: int = 504
) -> tuple[bytes, str]:
    """
    Validate, orient, and downscale oversized reference images strictly below 512x512 px
    (required by @cf/black-forest-labs/flux-2-klein-4b) while preserving aspect ratio.
    """
    if not raw_bytes:
        raise ImageGenerationError("Source image is empty.", status_code=400)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            oriented = ImageOps.exif_transpose(img)
            fmt = (oriented.format or img.format or "").upper()
            width, height = oriented.size
            needs_resize = width > max_dim or height > max_dim
            if oriented.mode not in ("RGB", "RGBA"):
                oriented = oriented.convert("RGB")
            if needs_resize:
                oriented.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            if fmt == "PNG" or oriented.mode == "RGBA":
                if oriented.mode != "RGBA":
                    oriented = oriented.convert("RGB")
                oriented.save(out_buf, format="PNG", optimize=True)
                return out_buf.getvalue(), "image/png"
            if oriented.mode != "RGB":
                oriented = oriented.convert("RGB")
            oriented.save(out_buf, format="JPEG", quality=92)
            return out_buf.getvalue(), "image/jpeg"
    except ImageGenerationError:
        raise
    except Exception:
        raise ImageGenerationError(
            "Uploaded source image is corrupted or not a supported PNG/JPG/WEBP image.",
            status_code=400,
        )


def _decode_and_store_cloudflare_result(
    *,
    resp: httpx.Response,
    target_model: str,
    final_prompt: str,
    original_prompt: str,
    current_user: User,
    db: Session,
    account_id: str,
    api_token: str,
    started: float,
    action_label: str = "Generated",
    filename_prefix: str = "cf",
    source_image_id: Optional[int] = None,
) -> dict:
    settings = get_settings()
    content_type = (resp.headers.get("content-type") or "").lower()
    resp_json = None
    if "application/json" in content_type:
        try:
            resp_json = resp.json()
        except Exception:
            resp_json = None

    if resp.status_code != 200 or (isinstance(resp_json, dict) and resp_json.get("success") is False):
        code, msg = _map_cloudflare_http_error(
            resp.status_code,
            resp_json,
            resp.text,
            target_model,
            account_id,
            api_token,
        )
        raise ImageGenerationError(msg, status_code=code)

    raw_bytes: bytes = b""
    mime_type: Optional[str] = None

    if isinstance(resp_json, dict):
        result_obj = resp_json.get("result")
        b64_str = result_obj.get("image") if isinstance(result_obj, dict) else None
        if isinstance(b64_str, str) and b64_str.strip():
            try:
                raw_bytes = base64.b64decode(b64_str.strip())
            except Exception:
                raw_bytes = b""
            mime_type = _detect_image_mime(raw_bytes, "image/jpeg")
    elif content_type.startswith("image/"):
        raw_bytes = resp.content
        mime_type = _detect_image_mime(raw_bytes, content_type)

    if not raw_bytes or not mime_type:
        raise ImageGenerationError(
            f"Cloudflare model '{target_model}' returned an empty or invalid image payload.",
            status_code=502,
        )

    if len(raw_bytes) > MAX_GENERATED_IMAGE_BYTES:
        raise ImageGenerationError(
            "Generated image exceeds the 15 MB safety size limit.",
            status_code=413,
        )

    ext = _MIME_TO_EXT.get(mime_type, "jpg")
    safe_filename = f"{filename_prefix}_{uuid.uuid4().hex[:12]}.{ext}"
    storage_dir = safe_user_storage_dir(settings.UPLOAD_DIR, current_user.id, "generated")
    stored_path = storage_dir / safe_filename
    stored_path.write_bytes(raw_bytes)

    row = UploadedImage(
        user_id=current_user.id,
        filename=safe_filename,
        stored_path=str(stored_path),
        mime_type=mime_type,
        file_size=len(raw_bytes),
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    b64_out = base64.b64encode(raw_bytes).decode("ascii")

    result = {
        "image_id": row.id,
        "filename": row.filename,
        "image_url": f"/api/images/generated/{row.id}",
        "image_data_url": f"data:{mime_type};base64,{b64_out}",
        "mime_type": mime_type,
        "file_size": len(raw_bytes),
        "model": target_model,
        "prompt": final_prompt,
        "original_prompt": original_prompt,
        "caption": f"{action_label} with **{target_model}** in {(elapsed_ms / 1000):.1f}s.",
        "generation_time_ms": elapsed_ms,
    }
    if source_image_id is not None:
        result["source_image_id"] = source_image_id
    return result


def prepare_safe_image_prompt(raw_prompt: str) -> str:
    """
    Normalize conversational wrappers and obvious safe typos into a concise, neutral
    image prompt while preserving the user's intended subject without inventing details.
    """
    cleaned = re.sub(r"\s+", " ", (raw_prompt or "")).strip().rstrip("?! ")
    if not cleaned:
        return ""

    # Correct clear harmless typos token-by-token without modifying unknown words
    def _fix_word(match: re.Match) -> str:
        word = match.group(0)
        fixed = _SAFE_TYPO_MAP.get(word.lower())
        return fixed if fixed else word

    spell_normalized = re.sub(r"[A-Za-z]+", _fix_word, cleaned)
    stripped = _WRAPPER_PREFIX_RE.sub("", spell_normalized).strip()
    stripped = _ACTION_CONTAINER_PREFIX_RE.sub("", stripped).strip()
    stripped = _LEADING_ARTICLE_RE.sub("", stripped).strip()
    if stripped:
        without_trailing = _TRAILING_GENERIC_CONTAINER_RE.sub("", stripped).strip()
        if without_trailing:
            stripped = _LEADING_ARTICLE_RE.sub("", without_trailing).strip()

    candidate = (stripped or spell_normalized or cleaned).strip(" .,!?")
    return candidate[:500]


def _get_cf_http_client(timeout_seconds: int) -> httpx.AsyncClient:
    global _HTTP_CLIENT, _HTTP_CLIENT_TIMEOUT
    with _HTTP_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed or _HTTP_CLIENT_TIMEOUT != timeout_seconds:
            _HTTP_CLIENT = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=float(timeout_seconds), write=15.0, pool=10.0)
            )
            _HTTP_CLIENT_TIMEOUT = timeout_seconds
        return _HTTP_CLIENT


class ImageGenerationError(Exception):
    """Structured user-safe image generation error with HTTP status code."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def has_valid_cloudflare_credentials() -> bool:
    settings = get_settings()
    acc = (settings.CLOUDFLARE_ACCOUNT_ID or "").strip()
    tok = (settings.CLOUDFLARE_API_TOKEN or "").strip()
    return (
        bool(acc)
        and bool(tok)
        and acc.lower() not in _PLACEHOLDER_VALUES
        and tok.lower() not in _PLACEHOLDER_VALUES
    )


def _sanitize_cf_text(text: str, account_id: str, api_token: str) -> str:
    msg = str(text or "")
    if api_token:
        msg = msg.replace(api_token, "[REDACTED]")
    if account_id:
        msg = msg.replace(account_id, "[REDACTED_ACCOUNT]")
    return msg


def _detect_image_mime(raw: bytes, hinted_mime: str = "") -> Optional[str]:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"WEBP":
        return "image/webp"
    cleaned_hint = (hinted_mime or "").split(";")[0].strip().lower()
    if cleaned_hint in _MIME_TO_EXT:
        return cleaned_hint
    return None


def _map_cloudflare_http_error(
    status_code: int,
    response_json: Optional[dict],
    raw_text: str,
    model_name: str,
    account_id: str,
    api_token: str,
) -> tuple[int, str]:
    errors_list = []
    if isinstance(response_json, dict):
        errors_list = response_json.get("errors") or []
    first_err = errors_list[0] if errors_list and isinstance(errors_list[0], dict) else {}
    err_code = first_err.get("code")
    err_msg = _sanitize_cf_text(
        first_err.get("message") or raw_text, account_id, api_token
    )
    lowered = err_msg.lower()

    # Keep upstream auth separate from app JWT 401 so frontend does not drop user session
    if (
        status_code in (401, 403)
        or err_code in (9106, 10000, 10001)
        or "authentication" in lowered
        or "unauthorized" in lowered
        or "invalid access" in lowered
    ):
        return (
            503,
            "Cloudflare API authentication failed. Verify CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in AIVORA/backend/.env.",
        )
    if (
        status_code == 429
        or "rate limit" in lowered
        or "quota" in lowered
        or "exceeded" in lowered
        or "neurons" in lowered
    ):
        return (
            429,
            "Cloudflare Workers AI quota or rate limit exceeded. Wait a moment or check your Workers AI usage in the Cloudflare dashboard.",
        )
    if (
        err_code in (3030,)
        or any(keyword in lowered for keyword in _MODERATION_KEYWORDS)
    ):
        return (
            422,
            "Cloudflare's content safety filter blocked this image prompt. Please rephrase with a clear, safe visual description (for example, a nature scene, object, animal, or futuristic city).",
        )
    if (
        status_code in (400, 404)
        or err_code == 7000
        or "no route for that uri" in lowered
        or "model" in lowered
    ):
        return (
            400,
            f"Cloudflare image model '{model_name}' failed ({err_msg[:180] or 'invalid request'}). Verify CLOUDFLARE_IMAGE_MODEL (e.g. @cf/black-forest-labs/flux-1-schnell).",
        )
    return (
        502,
        f"Cloudflare Workers AI error ({status_code}): {err_msg[:200] or 'unexpected response'}.",
    )


async def generate_image_with_cloudflare(
    prompt: str,
    current_user: User,
    db: Session,
    requested_model: Optional[str] = None,
) -> dict:
    settings = get_settings()
    account_id = (settings.CLOUDFLARE_ACCOUNT_ID or "").strip()
    api_token = (settings.CLOUDFLARE_API_TOKEN or "").strip()
    target_model = (requested_model or settings.effective_cloudflare_image_model).strip()
    if not target_model:
        target_model = "@cf/black-forest-labs/flux-1-schnell"

    if (
        not account_id
        or not api_token
        or account_id.lower() in _PLACEHOLDER_VALUES
        or api_token.lower() in _PLACEHOLDER_VALUES
    ):
        raise ImageGenerationError(
            "Cloudflare Workers AI credentials are not configured. Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in AIVORA/backend/.env and restart the backend.",
            status_code=503,
        )

    final_prompt = prepare_safe_image_prompt(prompt) or (prompt or "").strip()
    logger.info(
        "Cloudflare image request prepared (user=%s, model=%s, final_prompt=%r)",
        current_user.id,
        target_model,
        _sanitize_cf_text(final_prompt, account_id, api_token)[:220],
    )

    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{target_model}"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": final_prompt,
        "steps": 4,
    }

    client = _get_cf_http_client(int(settings.CLOUDFLARE_TIMEOUT_SECONDS))
    started = time.perf_counter()

    try:
        resp = await client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException:
        raise ImageGenerationError(
            "Cloudflare Workers AI request timed out. Please try again.",
            status_code=504,
        )
    except httpx.RequestError as exc:
        safe = _sanitize_cf_text(str(exc), account_id, api_token)
        raise ImageGenerationError(
            f"Network error reaching Cloudflare Workers AI: {safe[:160]}",
            status_code=502,
        )

    return _decode_and_store_cloudflare_result(
        resp=resp,
        target_model=target_model,
        final_prompt=final_prompt,
        original_prompt=prompt,
        current_user=current_user,
        db=db,
        account_id=account_id,
        api_token=api_token,
        started=started,
        action_label="Generated",
        filename_prefix="cf",
    )


async def edit_image_with_cloudflare(
    *,
    prompt: str,
    source_bytes: bytes,
    source_mime: str,
    current_user: User,
    db: Session,
    source_image_id: Optional[int] = None,
    requested_model: Optional[str] = None,
) -> dict:
    """
    Perform real image-to-image editing via Cloudflare Workers AI (FLUX.2 Klein 4B by default)
    using multipart/form-data (`prompt` + `input_image_0`), saving output as a brand-new image.
    """
    settings = get_settings()
    account_id = (settings.CLOUDFLARE_ACCOUNT_ID or "").strip()
    api_token = (settings.CLOUDFLARE_API_TOKEN or "").strip()
    target_model = (requested_model or settings.effective_cloudflare_image_edit_model).strip()
    if not target_model:
        target_model = "@cf/black-forest-labs/flux-2-klein-4b"

    if (
        not account_id
        or not api_token
        or account_id.lower() in _PLACEHOLDER_VALUES
        or api_token.lower() in _PLACEHOLDER_VALUES
    ):
        raise ImageGenerationError(
            "Cloudflare Workers AI credentials are not configured for image editing. Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in AIVORA/backend/.env.",
            status_code=503,
        )

    prepared_bytes, prepared_mime = prepare_input_image_for_edit(source_bytes, source_mime)
    final_prompt = prepare_safe_edit_prompt(prompt) or (prompt or "").strip()
    if not final_prompt:
        raise ImageGenerationError("Image editing prompt cannot be empty.", status_code=400)

    logger.info(
        "Cloudflare image edit prepared (user=%s, source_image_id=%s, model=%s, input_bytes=%s, final_prompt=%r)",
        current_user.id,
        source_image_id,
        target_model,
        len(prepared_bytes),
        _sanitize_cf_text(final_prompt, account_id, api_token)[:220],
    )

    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{target_model}"
    headers = {"Authorization": f"Bearer {api_token}"}
    upload_ext = _MIME_TO_EXT.get(prepared_mime, "jpg")
    form_data = {"prompt": final_prompt}
    form_files = {"input_image_0": (f"source.{upload_ext}", prepared_bytes, prepared_mime)}

    client = _get_cf_http_client(int(settings.CLOUDFLARE_TIMEOUT_SECONDS))
    started = time.perf_counter()

    try:
        resp = await client.post(url, headers=headers, data=form_data, files=form_files)
    except httpx.TimeoutException:
        raise ImageGenerationError(
            "Cloudflare Workers AI image editing request timed out. Please try again.",
            status_code=504,
        )
    except httpx.RequestError as exc:
        safe = _sanitize_cf_text(str(exc), account_id, api_token)
        raise ImageGenerationError(
            f"Network error reaching Cloudflare Workers AI: {safe[:160]}",
            status_code=502,
        )

    return _decode_and_store_cloudflare_result(
        resp=resp,
        target_model=target_model,
        final_prompt=final_prompt,
        original_prompt=prompt,
        current_user=current_user,
        db=db,
        account_id=account_id,
        api_token=api_token,
        started=started,
        action_label="Edited",
        filename_prefix="cf_edit",
        source_image_id=source_image_id,
    )
