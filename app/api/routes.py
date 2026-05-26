"""
routes.py
POST /api/converse — accepts audio + session context, returns an SSE stream.

SSE event sequence per request:
  1. status      {"message": "Processing audio..."}
  2. stt_result  {"transcript": "..."}
  3. text_chunk  {"text": "sentence..."}         ← one per sentence
  4. audio_chunk {"audio": "<base64>", "fmt": "mp3"}  ← one per sentence
  5. done        {"session_id": "..."}
  6. error       {"message": "..."}              ← on validation failure or exception

Input validation layer rejects bad requests before any expensive processing runs.
"""

import asyncio
import base64
import json
import logging
import re
import uuid

from fastapi import APIRouter, File, Form, UploadFile, Depends
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage

from app.graph.builder import app_graph
from app.services.audio_service import synthesise, transcribe
from app.api.auth import get_current_user, UserContext

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_AUDIO_BYTES = 10 * 1024 * 1024          # 10 MB hard limit
MIN_AUDIO_BYTES = 512                        # < 512 bytes is almost certainly silence/corrupt
ALLOWED_AUDIO_TYPES = {                      # MIME types accepted from MediaRecorder
    "audio/webm",
    "audio/webm;codecs=opus",
    "audio/ogg",
    "audio/ogg;codecs=opus",
    "audio/wav",
    "audio/wave",
    "audio/x-wav",
    "audio/mp4",
    "application/octet-stream",             # Some browsers send this for webm
}
SESSION_ID_RE = re.compile(r"^[\w\-]{1,128}$")   # alphanumeric, hyphens, underscores, max 128 chars
PATIENT_ID_RE = re.compile(r"^[\w\-\s]{1,64}$")  # same plus spaces, max 64 chars


# ---------------------------------------------------------------------------
# Markdown → plain text (for TTS only — display keeps the original)
# ---------------------------------------------------------------------------

def _strip_markdown_for_tts(text: str) -> str:
    """
    Convert markdown-formatted text to clean prose for TTS.
    The display layer keeps the original markdown; this copy is TTS-only.
    """
    # Headers: ## Title → Title
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Bold + italic: ***x***, **x**, *x*, __x__, _x_
    text = re.sub(r"\*{1,3}(.+?)\*{1,3}", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"_{1,3}(.+?)_{1,3}", r"\1", text, flags=re.DOTALL)
    # Inline code: `code`
    text = re.sub(r"`{1,3}(.+?)`{1,3}", r"\1", text, flags=re.DOTALL)
    # Links: [text](url) → text
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    # Images: ![alt](url) → alt
    text = re.sub(r"!\[([^\]]*)\]\([^\)]+\)", r"\1", text)
    # Bullet list markers (- / * / +) — keep the content
    text = re.sub(r"^[ \t]*[-*+]\s+", "", text, flags=re.MULTILINE)
    # Numbered list markers
    text = re.sub(r"^[ \t]*\d+\.\s+", "", text, flags=re.MULTILINE)
    # Blockquotes
    text = re.sub(r"^>\s*", "", text, flags=re.MULTILINE)
    # Horizontal rules
    text = re.sub(r"^[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    # HTML tags (if any sneak through)
    text = re.sub(r"<[^>]+>", "", text)
    # Collapse excessive whitespace / newlines into a single space
    text = re.sub(r"\n+", " ", text)
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------

def _sse_event(event: str, data: dict) -> str:
    """Format a single SSE event string."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _extract_text(content) -> str:
    """
    Safely extract a plain string from an AIMessage content field.

    Gemini via LangChain can return:
      - str                        → use directly
      - list[str | dict]           → concatenate all text parts
      - anything else              → coerce with str()
    """
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                # Content parts look like {"type": "text", "text": "..."}
                parts.append(item.get("text", ""))
        return " ".join(p for p in parts if p).strip()

    return str(content)


def _split_sentences(text: str) -> list[str]:
    """
    Split a plain string into natural sentences for sentence-buffered TTS.
    Always operates on a str — use _extract_text() first.
    """
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

def _validate_inputs(
    audio_bytes: bytes,
    content_type: str,
    session_id: str,
    patient_id: str,
) -> str | None:
    """
    Validate all user inputs before any processing begins.
    Returns an error message string if invalid, None if all OK.
    """
    # ── Audio size ────────────────────────────────────────────
    if len(audio_bytes) < MIN_AUDIO_BYTES:
        return (
            f"Audio recording is too short or empty ({len(audio_bytes)} bytes). "
            "Please hold the button and speak clearly, then release."
        )

    if len(audio_bytes) > MAX_AUDIO_BYTES:
        return (
            f"Audio file exceeds the 10 MB limit ({len(audio_bytes) // (1024*1024):.1f} MB). "
            "Please keep recordings under 60 seconds."
        )

    # ── Audio content-type ────────────────────────────────────
    # Normalise: strip parameters for comparison (e.g. "audio/webm; codecs=opus" → "audio/webm")
    base_type = content_type.split(";")[0].strip().lower() if content_type else ""
    if base_type and base_type not in ALLOWED_AUDIO_TYPES and content_type.lower() not in ALLOWED_AUDIO_TYPES:
        return (
            f"Unsupported audio format '{content_type}'. "
            "Please use a modern browser (Chrome / Firefox / Edge) which records in WebM or OGG."
        )

    # ── session_id ────────────────────────────────────────────
    if not SESSION_ID_RE.match(session_id):
        return (
            "Invalid session_id. Must be 1–128 characters: letters, digits, hyphens, underscores only."
        )

    # ── patient_id ────────────────────────────────────────────
    if not PATIENT_ID_RE.match(patient_id):
        return (
            "Invalid patient_id. Must be 1–64 characters: letters, digits, hyphens, underscores, spaces only."
        )

    return None  # All good


# ---------------------------------------------------------------------------
# SSE endpoint
# ---------------------------------------------------------------------------

@router.post("/converse")
async def converse(
    audio: UploadFile = File(..., description="Audio file from MediaRecorder (WebM/WAV)"),
    session_id: str = Form(default="default-session"),
    user: UserContext = Depends(get_current_user),
):

    """
    Main voice conversation endpoint.
    Accepts multipart/form-data with an audio file and optional session metadata.
    Returns a text/event-stream (SSE) response.
    """
    audio_bytes = await audio.read()
    content_type = audio.content_type or ""

    async def event_generator():
        try:
            patient_id = user.user_id
            # ── 0. Input validation (before any expensive work) ───────────
            validation_error = _validate_inputs(
                audio_bytes, content_type, session_id, patient_id
            )
            if validation_error:
                yield _sse_event("error", {"message": validation_error})
                return

            # ── 1. Status ──────────────────────────────────────────────────
            yield _sse_event("status", {"message": "Processing audio..."})

            # ── 2. STT ────────────────────────────────────────────────────
            transcript = await transcribe(audio_bytes)

            if not transcript or not transcript.strip():
                yield _sse_event("error", {
                    "message": (
                        "Could not understand the audio. Please speak clearly and try again. "
                        "Make sure your microphone is not muted."
                    )
                })
                return

            # Sanity-check transcript length (Whisper occasionally hallucinates long strings)
            if len(transcript) > 2000:
                transcript = transcript[:2000]
                logger.warning("[session=%s] Transcript truncated at 2000 chars", session_id)

            yield _sse_event("stt_result", {"transcript": transcript})
            logger.info("[session=%s] Transcript: %r", session_id, transcript)

            # ── 3. LangGraph invocation ───────────────────────────────────
            # Pass ONLY the new message — MemorySaver (keyed by thread_id=session_id)
            # automatically appends it to the existing conversation history.
            # Passing the full history here would duplicate every prior message.
            initial_state = {
                "messages": [HumanMessage(content=transcript)],
                "intent": None,
                "patient_id": patient_id,
                "target_specialty": None,
                "booking_status": None,
                "audio_chunks": [],
                "chat_summary": "",   # populated by prune_messages_node when context overflows
            }

            isolated_thread_id = f"{patient_id}_{session_id}"
            config = {"configurable": {"thread_id": isolated_thread_id}}
            final_state = await asyncio.to_thread(
                app_graph.invoke, initial_state, config
            )

            # Extract the last AI message as the response text
            ai_messages = [m for m in final_state["messages"] if isinstance(m, AIMessage)]
            if not ai_messages:
                yield _sse_event("error", {"message": "The AI did not produce a response. Please try again."})
                return

            # Gemini can return content as a list of parts, not a plain str
            raw_content = ai_messages[-1].content
            response_text = _extract_text(raw_content)

            if not response_text.strip():
                yield _sse_event("error", {"message": "The AI returned an empty response. Please try again."})
                return
            # MemorySaver persists the state automatically — no manual save needed

            # ── 4. Sentence-buffered TTS streaming ────────────────────────
            sentences = _split_sentences(response_text)
            for sentence in sentences:
                if not sentence:
                    continue

                # text_chunk carries the original markdown so the UI can render it
                yield _sse_event("text_chunk", {"text": sentence})

                try:
                    # Strip markdown before TTS so symbols aren't read aloud
                    tts_text = _strip_markdown_for_tts(sentence)
                    if tts_text:
                        audio_data = await synthesise(tts_text)
                        encoded = base64.b64encode(audio_data).decode("utf-8")
                        yield _sse_event("audio_chunk", {"audio": encoded, "fmt": "mp3"})
                except Exception as tts_err:
                    logger.warning("TTS failed for sentence %r: %s", sentence[:60], tts_err)
                    # Text chunk already sent — continue with next sentence

            # ── 5. Done ────────────────────────────────────────────────────
            yield _sse_event("done", {"session_id": session_id})

        except Exception as exc:
            logger.exception("[session=%s] Unhandled error in event_generator", session_id)
            yield _sse_event("error", {"message": "An unexpected server error occurred. Please try again."})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",   # Disable Nginx buffering for SSE
        },
    )
