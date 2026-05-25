"""
audio_service.py
Handles local STT (faster-whisper) and TTS (edge-tts).

Both operations are CPU-bound and run inside asyncio.to_thread()
so they never block the FastAPI event loop.
"""

import asyncio
import io
import logging
import warnings
from functools import lru_cache

# Suppress benign multiprocessing resource_tracker warnings on shutdown
warnings.filterwarnings("ignore", category=UserWarning, module="multiprocessing.resource_tracker")


import edge_tts
from faster_whisper import WhisperModel

from app.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Whisper model — loaded once at startup via get_whisper_model()
# ---------------------------------------------------------------------------

_whisper_model: WhisperModel | None = None


def load_whisper_model() -> WhisperModel:
    """Called once during app lifespan. Warm-loads the Whisper model."""
    global _whisper_model
    logger.info("Loading Whisper model: %s", settings.whisper_model)
    _whisper_model = WhisperModel(settings.whisper_model, device="cpu", compute_type="int8")
    logger.info("Whisper model loaded.")
    return _whisper_model


def get_whisper_model() -> WhisperModel:
    if _whisper_model is None:
        raise RuntimeError("Whisper model not loaded. Call load_whisper_model() at startup.")
    return _whisper_model


# ---------------------------------------------------------------------------
# Known Whisper hallucinations on short / silent / unsupported audio
# (normalised to lowercase for comparison)
# ---------------------------------------------------------------------------

_HALLUCINATIONS: set[str] = {
    "you", "you.", "you!", "you?",
    "thank you", "thank you.", "thanks", "thanks.",
    "thank you so much", "thank you so much.",
    "bye", "bye.", "bye bye", "bye bye.",
    ".", "..", "...",
    " ", "\n", "",
    "okay", "okay.", "ok", "ok.",
    "hmm", "hmm.", "hm", "hm.",
    "uh", "um", "uh-huh",
    "subtitles by", "subtitles:", "caption",
    "www.", "subscribe", "like and subscribe",
    "music", "[music]", "[ music ]",
    "(music)", "(silence)",
}


def _transcribe_sync(audio_bytes: bytes) -> str:
    """
    Synchronous transcription with VAD filter and hallucination rejection.
    Runs in a threadpool thread (never blocks the event loop).

    Returns:
        Transcribed text string, or "" if audio was silent / hallucinated.
    """
    model = get_whisper_model()
    audio_buffer = io.BytesIO(audio_bytes)

    segments, info = model.transcribe(
        audio_buffer,
        beam_size=5,
        vad_filter=True,            # Silero VAD: strips non-speech before decoding
        vad_parameters={
            "min_silence_duration_ms": 300,   # merge gaps < 300 ms
            "speech_pad_ms": 200,             # keep 200 ms padding around speech
        },
        no_speech_threshold=0.6,    # segments where P(no_speech) > 0.6 are dropped
        log_prob_threshold=-1.0,    # drop very uncertain segments
        condition_on_previous_text=False,  # prevents "compounding" hallucinations
    )

    # Collect only segments that pass the no-speech filter
    parts = []
    for seg in segments:
        if seg.no_speech_prob < 0.6:
            parts.append(seg.text.strip())

    transcript = " ".join(parts).strip()

    # Reject known Whisper hallucinations
    if transcript.lower() in _HALLUCINATIONS:
        logger.warning(
            "STT hallucination detected and suppressed: %r (lang=%s, prob=%.2f)",
            transcript, info.language, info.language_probability,
        )
        return ""

    logger.info(
        "STT transcript: %r (lang=%s, prob=%.2f)",
        transcript, info.language, info.language_probability,
    )
    return transcript


async def transcribe(audio_bytes: bytes) -> str:
    """Async wrapper — runs STT in a thread to avoid blocking the event loop."""
    return await asyncio.to_thread(_transcribe_sync, audio_bytes)


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------

async def synthesise(text: str) -> bytes:
    """
    Async TTS using edge-tts.
    Returns raw MP3 bytes for the given text sentence.
    """
    voice = settings.edge_tts_voice
    communicate = edge_tts.Communicate(text, voice)

    mp3_chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            mp3_chunks.append(chunk["data"])

    audio_bytes = b"".join(mp3_chunks)
    logger.debug("TTS synthesised %d bytes for text: %r", len(audio_bytes), text[:60])
    return audio_bytes
