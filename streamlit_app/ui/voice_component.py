"""Streamlit voice recording (STT via Gemini) and browser Text-to-Speech (TTS) playback."""

from __future__ import annotations

import hashlib
import json

import streamlit as st
import streamlit.components.v1 as components

from services.multimodal_service import transcribe_voice_bytes


def render_voice_input_widget(*, language: str = "auto", model_name: str = "") -> str | None:
    """
    Render native browser microphone recording via st.audio_input and transcribe once per clip.
    Returns freshly transcribed text when a new recording arrives, else None.
    """
    audio_file = st.audio_input("Voice Input (Click mic to record, click stop to transcribe)", key="aivora_voice_mic")
    if audio_file is None:
        return None

    raw_bytes = audio_file.getvalue()
    if not raw_bytes or len(raw_bytes) < 64:
        st.warning("Recorded audio was empty. Please speak clearly into the microphone and try again.")
        return None

    clip_hash = hashlib.sha256(raw_bytes).hexdigest()
    if st.session_state.get("_last_voice_hash") == clip_hash:
        return None

    st.session_state["_last_voice_hash"] = clip_hash
    with st.spinner("Transcribing voice recording with Gemini..."):
        try:
            res = transcribe_voice_bytes(
                audio_bytes=raw_bytes,
                mime_type=getattr(audio_file, "type", "") or "audio/wav",
                language=language or "auto",
                filename=getattr(audio_file, "name", "") or "recording.wav",
                model_name=model_name or None,
            )
            transcript = (res.get("transcript") or "").strip()
            if transcript:
                return transcript
            st.warning("No speech detected in recording.")
        except Exception as exc:
            st.error(str(exc))
    return None


def speak_text_browser(text: str, *, rate: float = 1.0, language: str = "auto") -> None:
    """Trigger safe browser Web Speech API synthesis for assistant replies."""
    cleaned = " ".join((text or "").split())[:2500]
    if not cleaned:
        return
    lang_map = {
        "hi": "hi-IN",
        "kn": "kn-IN",
        "es": "es-ES",
        "fr": "fr-FR",
        "de": "de-DE",
        "en": "en-US",
    }
    bcp47 = lang_map.get((language or "auto").lower(), "en-US")
    payload_text = json.dumps(cleaned)
    safe_rate = max(0.5, min(2.0, float(rate or 1.0)))

    components.html(
        f"""
        <script>
        (function() {{
          try {{
            const synth = window.parent?.speechSynthesis || window.speechSynthesis;
            if (!synth) return;
            synth.cancel();
            const utt = new SpeechSynthesisUtterance({payload_text});
            utt.lang = {json.dumps(bcp47)};
            utt.rate = {safe_rate};
            synth.speak(utt);
          }} catch (e) {{}}
        }})();
        </script>
        """,
        height=0,
    )
