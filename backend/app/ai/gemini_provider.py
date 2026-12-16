import asyncio
import base64
import hashlib
import logging
import random
import re
import threading
import time
from typing import AsyncGenerator, Optional
from google import genai
from google.genai import types

from app.ai.base_provider import BaseAIProvider, ProviderError
from app.config import get_settings

logger = logging.getLogger("aivora.gemini")

_RETIRED_MODEL_PREFIXES = ("gemini-1.", "gemini-2.0-", "gemini-2.5-")

CURATED_GEMINI_MODELS = [
    {
        "name": "gemini-3.1-flash-lite",
        "display_name": "Gemini 3.1 Flash-Lite (Primary)",
        "supports_vision": True,
        "description": "Fast, stable multimodal Flash-Lite model ideal for chat, RAG, flowcharts, and coding.",
    },
    {
        "name": "gemini-3.5-flash-lite",
        "display_name": "Gemini 3.5 Flash-Lite (Verified Fallback)",
        "supports_vision": True,
        "description": "Multimodal Flash-Lite model used for resilience fallback.",
    },
    {
        "name": "gemini-3.8-flash",
        "display_name": "Gemini 3.8 Flash",
        "supports_vision": True,
        "description": "Higher-reasoning Flash model.",
    },
    {
        "name": "gemini-4-hydrogen",
        "display_name": "Gemini 4 Hydrogen",
        "supports_vision": True,
        "description": "High-efficiency Gemini 4 model.",
    },
    {
        "name": "gemini-4-neon",
        "display_name": "Gemini 4 Neon",
        "supports_vision": True,
        "description": "Frontier Gemini 4 model.",
    },
    {
        "name": "gemini-4-carbon",
        "display_name": "Gemini 4 Carbon",
        "supports_vision": True,
        "description": "Flagship Gemini 4 reasoning model.",
    },
]

_PLACEHOLDER_KEYS = {
    "",
    "your_key_here",
    "your_gemini_api_key_here",
    "replace_with_gemini_api_key",
    "changeme",
}

_CLIENT_LOCK = threading.Lock()
_CLIENT_CACHE: dict[tuple[str, int], genai.Client] = {}
_PROBE_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_PROBE_TTL_SECONDS = 30.0


def _clear_gemini_caches() -> None:
    with _CLIENT_LOCK:
        _CLIENT_CACHE.clear()
        _PROBE_CACHE.clear()


def _is_retired_model(model_name: str) -> bool:
    lowered = (model_name or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in _RETIRED_MODEL_PREFIXES)


def _extract_retry_after_seconds(exc: Exception) -> Optional[float]:
    """Read numeric Retry-After header or SDK retry hint without exceeding safe bounds."""
    for attr in ("response",):
        resp = getattr(exc, attr, None)
        headers = getattr(resp, "headers", None) if resp is not None else None
        if headers and hasattr(headers, "get"):
            raw = headers.get("retry-after") or headers.get("Retry-After")
            if raw:
                try:
                    val = float(str(raw).strip())
                    if val > 0:
                        return min(val, 6.0)
                except ValueError:
                    pass
    headers = getattr(exc, "headers", None)
    if headers and hasattr(headers, "get"):
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw:
            try:
                val = float(str(raw).strip())
                if val > 0:
                    return min(val, 6.0)
            except ValueError:
                pass
    match = re.search(r"retry(?:\s+after|\s+in)?[:\s]+(\d+(?:\.\d+)?)\s*s", str(exc or ""), re.I)
    if match:
        try:
            val = float(match.group(1))
            if val > 0:
                return min(val, 6.0)
        except ValueError:
            pass
    return None


def _compute_backoff(attempt: int, retry_after: Optional[float] = None) -> float:
    jitter = random.uniform(0.05, 0.35)
    exp_delay = min(0.55 * (2**attempt) + jitter, 4.0)
    if retry_after is not None:
        return min(max(retry_after, exp_delay), 6.0)
    return exp_delay


class GeminiProvider(BaseAIProvider):
    """Official Google Gemini Developer API adapter using google-genai with backoff & verified fallback."""

    provider_name = "gemini"
    mode = "gemini"

    def __init__(self, api_key: Optional[str] = None, timeout_seconds: Optional[int] = None):
        settings = get_settings()
        self.api_key = (api_key if api_key is not None else settings.GEMINI_API_KEY).strip()
        self.timeout_seconds = timeout_seconds or settings.GEMINI_TIMEOUT_SECONDS
        self.last_used_model: str = ""

    def _has_valid_key_format(self) -> bool:
        return bool(self.api_key) and self.api_key.lower() not in _PLACEHOLDER_KEYS

    def _key_fingerprint(self) -> str:
        return hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()[:16]

    def _sanitize_error(self, message: str) -> str:
        msg = str(message or "")
        if self.api_key:
            msg = msg.replace(self.api_key, "[REDACTED]")
        return msg

    def _create_client(self, timeout_ms: Optional[int] = None) -> genai.Client:
        if not self._has_valid_key_format():
            raise ProviderError(
                "GEMINI_API_KEY is not configured. Open AIVORA/backend/.env, set GEMINI_API_KEY=your_google_ai_studio_key, and restart the backend."
            )
        effective_timeout = int(timeout_ms or (self.timeout_seconds * 1000))
        cache_key = (self.api_key, effective_timeout)
        with _CLIENT_LOCK:
            cached = _CLIENT_CACHE.get(cache_key)
            if cached is not None:
                return cached
            client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=effective_timeout),
            )
            if len(_CLIENT_CACHE) >= 4:
                _CLIENT_CACHE.clear()
            _CLIENT_CACHE[cache_key] = client
            return client

    def _map_api_error(self, exc: Exception, model_name: str = "") -> tuple[str, str]:
        """Return (state, safe_message) for Gemini SDK errors without ever exposing secrets."""
        raw = self._sanitize_error(str(exc))
        code = getattr(exc, "code", None)
        status = str(getattr(exc, "status", "") or "")
        lowered = raw.lower()

        if (
            code in (401, 403)
            or "api_key_invalid" in lowered
            or "api key not valid" in lowered
            or "permission_denied" in lowered
        ):
            return (
                "auth_error",
                "Invalid or unauthorized Gemini API key. Verify GEMINI_API_KEY in AIVORA/backend/.env.",
            )
        if (
            code == 429
            or "resource_exhausted" in lowered
            or "quota" in lowered
            or "rate limit" in lowered
        ):
            return (
                "rate_limited",
                f"Gemini API rate limit or quota exceeded for '{model_name or 'Gemini'}'. Wait a moment or check Google AI Studio quota.",
            )
        if code == 404 or "not_found" in lowered or "is not found" in lowered or "no longer available" in lowered:
            return (
                "model_missing",
                f"Gemini model '{model_name}' is unavailable or retired for your API key.",
            )
        if (
            code in (500, 502, 503, 504)
            or "unavailable" in lowered
            or "high demand" in lowered
            or "overloaded" in lowered
        ):
            code_label = f"HTTP {code}" if code else (status or "503")
            brief = (
                "Model is experiencing temporary high demand."
                if ("high demand" in lowered or "overloaded" in lowered)
                else raw[:140]
            )
            return (
                "starting",
                f"Google Gemini API temporarily unavailable ({code_label} on {model_name or 'Gemini'}). {brief} Please retry shortly.",
            )
        if (
            "timeout" in lowered
            or "timed out" in lowered
            or "connect" in lowered
            or "network" in lowered
            or "dns" in lowered
        ):
            return (
                "stopped",
                f"Network or timeout error reaching Gemini API ({model_name}). Check your internet connection and retry.",
            )
        return ("error", f"Gemini API error ({model_name}): {raw[:240]}")

    def _probe_sync(self, target_model: str, force_refresh: bool = False) -> dict:
        cache_key = (self._key_fingerprint(), target_model)
        if not force_refresh:
            with _CLIENT_LOCK:
                hit = _PROBE_CACHE.get(cache_key)
                if hit and (time.monotonic() - hit[0]) < _PROBE_TTL_SECONDS:
                    return dict(hit[1])

        client = self._create_client(timeout_ms=6000)
        listed: list[dict] = []
        for m in client.models.list():
            raw_name = getattr(m, "name", "") or ""
            short_name = raw_name.removeprefix("models/")
            if not short_name or _is_retired_model(short_name):
                continue
            actions = getattr(m, "supported_actions", None) or []
            if not actions or "generateContent" in actions:
                lower = short_name.lower()
                if "gemini" in lower and "embedding" not in lower and "-image" not in lower:
                    listed.append(
                        {
                            "name": short_name,
                            "display_name": getattr(m, "display_name", short_name) or short_name,
                            "supports_vision": True,
                            "download_complete": True,
                        }
                    )

        curated_order = {c["name"]: idx for idx, c in enumerate(CURATED_GEMINI_MODELS)}
        listed.sort(key=lambda item: (0 if item["name"] in curated_order else 1, curated_order.get(item["name"], 999), item["name"]))
        if not listed:
            listed = [
                {**c, "download_complete": True} for c in CURATED_GEMINI_MODELS
            ]

        model_names = {item["name"] for item in listed}
        ready = target_model in model_names or len(listed) > 0
        chosen = target_model if target_model in model_names else listed[0]["name"]

        result = {
            "provider": self.provider_name,
            "mode": self.mode,
            "state": "connected" if ready else "model_missing",
            "status_color": "green" if ready else "yellow",
            "gemini_available": ready,
            "configured_model": chosen,
            "model_ready": ready,
            "installed_models": listed,
            "message": f"Google Gemini API connected ({chosen}).",
            "instructions": [],
        }
        with _CLIENT_LOCK:
            if len(_PROBE_CACHE) >= 8:
                _PROBE_CACHE.clear()
            _PROBE_CACHE[cache_key] = (time.monotonic(), result)
        return dict(result)

    def _resolve_verified_candidates(self, client: genai.Client, primary_model: str) -> list[str]:
        """Build ordered [primary, ...verified_fallbacks] filtered against non-retired & account-available models."""
        settings = get_settings()
        raw_pool = [primary_model, *settings.effective_gemini_fallbacks]
        deduped = []
        for m in raw_pool:
            cleaned = (m or "").strip()
            if cleaned and cleaned not in deduped and not _is_retired_model(cleaned):
                deduped.append(cleaned)

        if not deduped:
            return []

        try:
            probe = self._probe_sync(deduped[0], force_refresh=False)
            available_names = {item["name"] for item in probe.get("installed_models", [])}
            if available_names:
                verified = [m for m in deduped if m in available_names]
                if verified:
                    return verified
        except Exception:
            # If probe fails transiently, keep explicit non-retired candidates rather than silently skipping
            pass
        return deduped

    async def is_available(self) -> bool:
        if not self._has_valid_key_format():
            return False
        status = await self.check_connection()
        return bool(status.get("gemini_available"))

    async def list_models(self) -> list[dict]:
        status = await self.check_connection()
        return status.get("installed_models", [])

    async def check_connection(self, model_name: Optional[str] = None, force_refresh: bool = False) -> dict:
        settings = get_settings()
        target_model = (model_name or settings.effective_gemini_model).strip() or "gemini-3.1-flash-lite"

        if not self._has_valid_key_format():
            return {
                "provider": self.provider_name,
                "mode": self.mode,
                "state": "not_configured",
                "status_color": "red",
                "gemini_available": False,
                "configured_model": target_model,
                "model_ready": False,
                "installed_models": [{**c, "download_complete": True} for c in CURATED_GEMINI_MODELS],
                "message": "GEMINI_API_KEY is not set. Add your Google AI Studio key to AIVORA/backend/.env.",
                "instructions": [
                    "Open AIVORA/backend/.env and set GEMINI_API_KEY=your_actual_google_ai_studio_key",
                    "Restart the AIVORA backend server, then click Retry.",
                ],
            }

        try:
            return await asyncio.to_thread(self._probe_sync, target_model, force_refresh)
        except Exception as exc:
            err_state, err_msg = self._map_api_error(exc, target_model)
            return {
                "provider": self.provider_name,
                "mode": self.mode,
                "state": err_state,
                "status_color": "yellow" if err_state in ("rate_limited", "starting", "model_missing") else "red",
                "gemini_available": False,
                "configured_model": target_model,
                "model_ready": False,
                "installed_models": [{**c, "download_complete": True} for c in CURATED_GEMINI_MODELS],
                "message": err_msg,
                "instructions": [
                    "Check GEMINI_API_KEY in AIVORA/backend/.env and verify internet connectivity.",
                ],
            }

    def _build_payload(
        self,
        messages: list[dict],
        images_base64: Optional[list[str]] = None,
    ) -> tuple[Optional[str], list[types.Content]]:
        system_parts: list[str] = []
        contents: list[types.Content] = []

        non_system = []
        for msg in messages:
            role = (msg.get("role") or "user").lower()
            text = (msg.get("content") or "").strip()
            if role == "system":
                if text:
                    system_parts.append(text)
            elif text or (role == "user" and images_base64):
                non_system.append((role, text))

        for idx, (role, text) in enumerate(non_system):
            gemini_role = "model" if role == "assistant" else "user"
            parts: list[types.Part] = []
            if text:
                parts.append(types.Part.from_text(text=text))
            if images_base64 and idx == len(non_system) - 1 and gemini_role == "user":
                for b64 in images_base64:
                    raw_bytes = base64.b64decode(b64)
                    mime = "image/png"
                    if raw_bytes.startswith(b"\xff\xd8\xff"):
                        mime = "image/jpeg"
                    elif raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
                        mime = "image/webp"
                    parts.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime))
            if contents and contents[-1].role == gemini_role:
                contents[-1].parts.extend(parts)
            else:
                contents.append(types.Content(role=gemini_role, parts=parts))

        if not contents:
            contents.append(
                types.Content(role="user", parts=[types.Part.from_text(text="Hello")])
            )

        system_instruction = "\n\n".join(system_parts) if system_parts else None
        return system_instruction, contents

    async def stream_chat(
        self,
        model: str,
        messages: list[dict],
        images_base64: Optional[list[str]] = None,
        metadata_out: Optional[dict] = None,
        timeout_seconds: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        settings = get_settings()
        primary_model = (model or settings.effective_gemini_model).strip() or "gemini-3.1-flash-lite"
        custom_timeout_ms = int(timeout_seconds * 1000) if timeout_seconds else None
        client = self._create_client(timeout_ms=custom_timeout_ms) if custom_timeout_ms else self._create_client()
        system_instruction, contents = self._build_payload(messages, images_base64)
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.6,
        )

        candidates = await asyncio.to_thread(self._resolve_verified_candidates, client, primary_model)
        if not candidates:
            raise ProviderError(
                f"Configured model '{primary_model}' is retired or unavailable and no verified fallback model is active."
            )

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        sentinel = object()

        def worker():
            emitted_any = False
            attempted: list[str] = []
            last_err_msg = ""
            active_client = client
            try:
                for candidate_model in candidates:
                    attempted.append(candidate_model)
                    max_attempts = 2
                    for attempt in range(max_attempts):
                        try:
                            stream = active_client.models.generate_content_stream(
                                model=candidate_model,
                                contents=contents,
                                config=config,
                            )
                            for chunk in stream:
                                txt = getattr(chunk, "text", None)
                                if txt:
                                    emitted_any = True
                                    loop.call_soon_threadsafe(queue.put_nowait, ("token", txt))
                            self.last_used_model = candidate_model
                            if isinstance(metadata_out, dict):
                                metadata_out["actual_model"] = candidate_model
                                metadata_out["fallback_used"] = candidate_model != primary_model
                                metadata_out["attempted_models"] = list(attempted)
                            return
                        except Exception as exc:
                            state, safe_msg = self._map_api_error(exc, candidate_model)
                            last_err_msg = safe_msg
                            retry_after = _extract_retry_after_seconds(exc)
                            logger.warning(
                                "Gemini stream failure (model=%s, attempt=%s, state=%s, retry_after=%s): %s",
                                candidate_model,
                                attempt + 1,
                                state,
                                retry_after,
                                self._sanitize_error(str(exc))[:260],
                            )

                            # Never retry or duplicate content if tokens already streamed
                            if emitted_any:
                                loop.call_soon_threadsafe(
                                    queue.put_nowait,
                                    ("error", f"Response stream interrupted on {candidate_model}: {safe_msg}"),
                                )
                                return

                            # Auth errors affect the API key globally; fail fast without useless retries
                            if state == "auth_error":
                                loop.call_soon_threadsafe(queue.put_nowait, ("error", safe_msg))
                                return

                            # Reset stale HTTP socket cache after network/timeout stalls before retrying
                            if state == "stopped":
                                with _CLIENT_LOCK:
                                    _CLIENT_CACHE.clear()
                                try:
                                    active_client = (
                                        self._create_client(timeout_ms=custom_timeout_ms)
                                        if custom_timeout_ms
                                        else self._create_client()
                                    )
                                except Exception:
                                    pass

                            # Missing/retired model -> immediately move to next verified fallback candidate
                            if state == "model_missing":
                                break

                            # Transient 429/5xx/network -> bounded exponential backoff with jitter & Retry-After
                            if state in ("starting", "rate_limited", "stopped") and attempt + 1 < max_attempts:
                                delay = _compute_backoff(attempt, retry_after)
                                time.sleep(delay)
                                continue
                            break

                summary = (
                    f"{last_err_msg} (Tried: {', '.join(attempted)})"
                    if len(attempted) > 1
                    else (last_err_msg or "Google Gemini API is temporarily unavailable.")
                )
                loop.call_soon_threadsafe(queue.put_nowait, ("error", summary))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, (sentinel, None))

        task = asyncio.create_task(asyncio.to_thread(worker))
        try:
            while True:
                kind, value = await queue.get()
                if kind is sentinel:
                    break
                if kind == "error":
                    raise ProviderError(value)
                yield value
        finally:
            await task

    async def chat_once(
        self,
        model: str,
        messages: list[dict],
        images_base64: Optional[list[str]] = None,
        timeout_seconds: Optional[int] = None,
    ) -> str:
        parts = []
        meta: dict = {}
        async for token in self.stream_chat(
            model,
            messages,
            images_base64=images_base64,
            metadata_out=meta,
            timeout_seconds=timeout_seconds,
        ):
            parts.append(token)
        return "".join(parts)

    @staticmethod
    def normalize_audio_mime_type(mime_type: str, filename: str = "") -> str:
        base = (mime_type or "").split(";")[0].strip().lower()
        alias_map = {
            "audio/x-wav": "audio/wav",
            "audio/wave": "audio/wav",
            "audio/vnd.wave": "audio/wav",
            "audio/mp3": "audio/mp3",
            "audio/mpeg": "audio/mp3",
            "audio/m4a": "audio/mp4",
            "audio/x-m4a": "audio/mp4",
            "video/webm": "audio/webm",
            "audio/opus": "audio/ogg",
        }
        base = alias_map.get(base, base)
        allowed = {
            "audio/webm",
            "audio/ogg",
            "audio/mp4",
            "audio/wav",
            "audio/mp3",
            "audio/aac",
            "audio/flac",
        }
        if base in allowed:
            return base
        lower_name = (filename or "").lower()
        ext_map = {
            ".webm": "audio/webm",
            ".ogg": "audio/ogg",
            ".opus": "audio/ogg",
            ".mp4": "audio/mp4",
            ".m4a": "audio/mp4",
            ".wav": "audio/wav",
            ".mp3": "audio/mp3",
            ".aac": "audio/aac",
            ".flac": "audio/flac",
        }
        for ext, mapped in ext_map.items():
            if lower_name.endswith(ext):
                return mapped
        raise ProviderError(
            f"Unsupported audio format '{mime_type or 'unknown'}'. Supported formats: WebM, OGG, MP4, WAV, MP3, AAC, FLAC."
        )

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        mime_type: str,
        language: str = "auto",
        filename: str = "",
        model: Optional[str] = None,
    ) -> dict:
        if not audio_bytes or len(audio_bytes) < 64:
            raise ProviderError("Recorded audio is empty. Please speak into the microphone and try again.")
        if len(audio_bytes) > 15 * 1024 * 1024:
            raise ProviderError("Audio recording exceeds the 15 MB upload limit.")

        normalized_mime = self.normalize_audio_mime_type(mime_type, filename=filename)
        settings = get_settings()
        primary_model = (model or settings.effective_gemini_model).strip() or "gemini-3.1-flash-lite"
        client = self._create_client()
        candidates = await asyncio.to_thread(self._resolve_verified_candidates, client, primary_model)
        if not candidates:
            raise ProviderError(
                f"Configured model '{primary_model}' is unavailable for audio transcription."
            )

        lang_hint = ""
        if language and language.lower() != "auto":
            lang_hint = f" Expected spoken language: {language}."

        prompt_text = (
            "Transcribe the user's speech from this audio clip accurately as plain text. "
            "Fix obvious proper nouns like 'AIVORA' if clearly intended, preserve punctuation, and return ONLY the transcribed words. "
            "Do NOT answer the prompt, do NOT add commentary, and if the audio contains only silence or noise with no intelligible speech, respond with exactly: [NO_SPEECH]."
            f"{lang_hint}"
        )

        contents = [
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(text=prompt_text),
                    types.Part.from_bytes(data=audio_bytes, mime_type=normalized_mime),
                ],
            )
        ]
        config = types.GenerateContentConfig(temperature=0.0)

        def _worker() -> dict:
            last_err_msg = ""
            attempted: list[str] = []
            active_client = client
            for candidate_model in candidates:
                attempted.append(candidate_model)
                for attempt in range(2):
                    try:
                        resp = active_client.models.generate_content(
                            model=candidate_model,
                            contents=contents,
                            config=config,
                        )
                        raw = (getattr(resp, "text", None) or "").strip()
                        if not raw or raw == "[NO_SPEECH]" or raw.strip("[](). ") == "NO_SPEECH":
                            raise ProviderError(
                                "No speech was detected in the recording. Please speak clearly and try again."
                            )
                        return {
                            "transcript": raw,
                            "model": candidate_model,
                            "mime_type": normalized_mime,
                            "bytes": len(audio_bytes),
                        }
                    except ProviderError:
                        raise
                    except Exception as exc:
                        state, safe_msg = self._map_api_error(exc, candidate_model)
                        last_err_msg = safe_msg
                        retry_after = _extract_retry_after_seconds(exc)
                        logger.warning(
                            "Gemini audio transcription failure (model=%s, attempt=%s, state=%s): %s",
                            candidate_model,
                            attempt + 1,
                            state,
                            self._sanitize_error(str(exc))[:240],
                        )
                        if state == "auth_error":
                            raise ProviderError(safe_msg)
                        if state == "stopped":
                            with _CLIENT_LOCK:
                                _CLIENT_CACHE.clear()
                            try:
                                active_client = self._create_client()
                            except Exception:
                                pass
                        if state == "model_missing":
                            break
                        if state in ("starting", "rate_limited", "stopped") and attempt == 0:
                            time.sleep(_compute_backoff(attempt, retry_after))
                            continue
                        break
            raise ProviderError(last_err_msg or "Speech transcription failed. Please try again.")

        return await asyncio.to_thread(_worker)
