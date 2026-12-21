"""
audio_service.py
STT via Groq Whisper API (serverless-friendly) and TTS via edge-tts.

Why Groq: the previous faster-whisper backend pulled a ~140 MB model into
process memory and exceeded Vercel function bundle limits. Groq's hosted
whisper-large-v3-turbo is significantly more accurate, faster, and zero-cold-start.
"""

import io
import logging
import re

import edge_tts
import httpx

from app.config import settings

logger = logging.getLogger(__name__)

# Hallucination allowlist — short outputs that whisper emits on silent / noise.
_HALLUCINATIONS: set[str] = {
    "you",
    "you.",
    "you!",
    "you?",
    "thank you",
    "thank you.",
    "thanks",
    "thanks.",
    "thank you so much",
    "thank you so much.",
    "bye",
    "bye.",
    "bye bye",
    "bye bye.",
    ".",
    "..",
    "...",
    " ",
    "\n",
    "",
    "okay",
    "okay.",
    "ok",
    "ok.",
    "hmm",
    "hmm.",
    "hm",
    "hm.",
    "uh",
    "um",
    "uh-huh",
    "subtitles by",
    "subtitles:",
    "caption",
    "www.",
    "subscribe",
    "like and subscribe",
    "music",
    "[music]",
    "[ music ]",
    "(music)",
    "(silence)",
}


# Module-level client; reused across requests to leverage HTTP/2 keep-alive.
_http_client: httpx.AsyncClient | None = None


def _client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(
            base_url=settings.groq_api_base,
            timeout=httpx.Timeout(20.0, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
        )
    return _http_client


async def transcribe(audio_bytes: bytes, content_type: str = "audio/webm", language: str = "") -> str:
    """
    Transcribe an audio blob via Groq's OpenAI-compatible Whisper endpoint.

    Returns the transcript or "" for known hallucinations / empty audio.
    """
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY is not configured.")

    # Map MIME → filename so the API picks the right decoder.
    ext_map = {
        "audio/webm": "audio.webm",
        "audio/webm;codecs=opus": "audio.webm",
        "audio/ogg": "audio.ogg",
        "audio/ogg;codecs=opus": "audio.ogg",
        "audio/wav": "audio.wav",
        "audio/wave": "audio.wav",
        "audio/x-wav": "audio.wav",
        "audio/mp4": "audio.m4a",
    }
    filename = ext_map.get(content_type.split(";", maxsplit=1)[0].lower(), "audio.webm")

    files = {"file": (filename, io.BytesIO(audio_bytes), content_type)}
    data = {
        "model": settings.groq_stt_model,
        "response_format": "json",
        "temperature": "0",
    }
    if language or settings.stt_language:
        # Empty means auto-detect, which Hindi and Hinglish speakers need.
        data["language"] = language or settings.stt_language

    try:
        resp = await _client().post("/audio/transcriptions", files=files, data=data)
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:500]
        logger.error("Groq STT %d: %s", exc.response.status_code, body)
        raise RuntimeError(f"Groq STT failed: {exc.response.status_code}") from exc
    except httpx.HTTPError as exc:
        logger.error("Groq STT transport error: %s", exc)
        raise

    transcript = (resp.json().get("text") or "").strip()

    if transcript.lower() in _HALLUCINATIONS:
        logger.info("STT hallucination suppressed: %r", transcript)
        return ""

    logger.info("STT transcript len=%d", len(transcript))
    return transcript


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------


_DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def voice_for(text: str) -> str:
    """Hindi voice for text with Devanagari in it, English voice otherwise."""
    return settings.edge_tts_voice_hi if _DEVANAGARI.search(text) else settings.edge_tts_voice


async def synthesise(text: str) -> bytes:
    """
    Async TTS via edge-tts. Returns raw MP3 bytes.
    Per-sentence call; the route layer parallelises across sentences.
    """
    voice = voice_for(text)
    communicate = edge_tts.Communicate(text, voice)

    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])

    audio_bytes = b"".join(chunks)
    logger.debug("TTS %d bytes for %r", len(audio_bytes), text[:60])
    return audio_bytes
