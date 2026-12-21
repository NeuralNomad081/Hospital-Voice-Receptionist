"""
routes.py
POST /api/converse — accepts audio + session context, returns SSE inline.

SSE event sequence per request:
  1. status      {"message": "Processing audio..."}
  2. stt_result  {"transcript": "..."}
  3. text_chunk  {"text": "sentence..."}         ← one per sentence
  4. audio_chunk {"audio": "<base64>", "fmt": "mp3"}  ← one per sentence
  5. done        {"session_id": "..."}
  6. error       {"message": "..."}              ← on validation failure or exception

This module is Vercel-compatible: no background tasks, no separate stream
endpoint, and no in-memory pub/sub bus.
"""

import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage

from app.api.auth import UserContext, require_owner
from app.api.limiter import limiter
from app.cache import get_redis_client
from app.config import settings
from app.graph.builder import app_graph
from app.services.audio_service import synthesise, transcribe

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MIN_AUDIO_BYTES = 512
ALLOWED_AUDIO_TYPES = {
    "audio/webm",
    "audio/webm;codecs=opus",
    "audio/ogg",
    "audio/ogg;codecs=opus",
    "audio/wav",
    "audio/wave",
    "audio/x-wav",
    "audio/mp4",
    "application/octet-stream",
}
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{8,128}$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _strip_markdown_for_tts(text: str) -> str:
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*{1,3}(.+?)\*{1,3}", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"_{1,3}(.+?)_{1,3}", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"`{1,3}(.+?)`{1,3}", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    text = re.sub(r"!\[([^\]]*)\]\([^\)]+\)", r"\1", text)
    text = re.sub(r"^[ \t]*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[ \t]*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^>\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\n+", " ", text)
    text = re.sub(r" {2,}", " ", text)
    return text.strip()


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get("text", ""))
        return " ".join(p for p in parts if p).strip()
    return str(content)


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _validate(audio_bytes: bytes, content_type: str, session_id: str) -> str | None:
    if len(audio_bytes) < MIN_AUDIO_BYTES:
        return "Audio recording is too short. Please hold the button and speak clearly, then release."
    if len(audio_bytes) > settings.max_audio_bytes:
        return f"Audio file exceeds the {settings.max_audio_bytes // (1024 * 1024)} MB limit."
    base_type = content_type.split(";", maxsplit=1)[0].strip().lower() if content_type else ""
    if base_type and base_type not in ALLOWED_AUDIO_TYPES and content_type.lower() not in ALLOWED_AUDIO_TYPES:
        return f"Unsupported audio format '{content_type}'."
    if not SESSION_ID_RE.match(session_id):
        return "Invalid session_id."
    return None


async def _maybe_aget_state(thread_id: str):
    """Use aget_state when available (AsyncPostgresSaver); fall back to get_state."""
    config = {"configurable": {"thread_id": thread_id}}
    if hasattr(app_graph, "aget_state"):
        try:
            return await app_graph.aget_state(config)
        except Exception as exc:
            logger.debug("aget_state failed, falling back to get_state: %s", exc)
    return await asyncio.to_thread(app_graph.get_state, config)


async def _ainvoke_graph(initial_state: dict, config: dict):
    if hasattr(app_graph, "ainvoke"):
        return await app_graph.ainvoke(initial_state, config)
    return await asyncio.to_thread(app_graph.invoke, initial_state, config)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/history")
@limiter.limit("60/minute")
async def get_history(
    request: Request,
    session_id: str,
    user: UserContext = Depends(require_owner),
):
    if not SESSION_ID_RE.match(session_id):
        return {"messages": []}

    isolated_thread_id = f"{user.user_id}_{session_id}"
    snapshot = await _maybe_aget_state(isolated_thread_id)
    if not snapshot or not getattr(snapshot, "values", None):
        return {"messages": []}

    messages = snapshot.values.get("messages", [])
    formatted = []
    for m in messages:
        if isinstance(m, HumanMessage):
            formatted.append({"role": "user", "text": m.content})
        elif isinstance(m, AIMessage):
            text = _extract_text(m.content)
            if text:
                formatted.append({"role": "ai", "text": text})
    return {"messages": formatted}


@router.get("/greet")
@limiter.limit("10/minute")
async def get_greeting(request: Request, user: UserContext = Depends(require_owner)):
    text = "Hi! I'm your assistant. Ask me what's on your calendar, or to book, move or cancel something."
    cache_key = "greeting_audio_v2"
    redis_client = get_redis_client()

    if redis_client is not None:
        try:
            cached = redis_client.get(cache_key)
            if cached:
                return {"audio": cached.decode("utf-8")}
        except Exception as exc:
            logger.warning("Redis read failed for greeting: %s", exc)

    try:
        audio_data = await synthesise(text)
        encoded = base64.b64encode(audio_data).decode("utf-8")
        if redis_client is not None:
            try:
                redis_client.setex(cache_key, 24 * 3600, encoded)
            except Exception as exc:
                logger.warning("Redis write failed for greeting: %s", exc)
        return {"audio": encoded}
    except Exception as exc:
        logger.error("Error synthesising greeting: %s", exc)
        return {"audio": ""}


@router.post("/converse")
@limiter.limit(settings.converse_rate_limit)
async def converse(
    request: Request,
    audio: UploadFile = File(..., description="Audio file from MediaRecorder (WebM/WAV)"),
    session_id: str = Form(default="default-session"),
    user: UserContext = Depends(require_owner),
):
    """
    Accepts audio + session_id, runs STT → LangGraph → TTS, and streams SSE
    inline on the same response. No background task, no /stream endpoint.
    """
    audio_bytes = await audio.read()
    content_type = audio.content_type or "audio/webm"
    user_id = user.user_id

    err = _validate(audio_bytes, content_type, session_id)
    if err:
        return JSONResponse(status_code=400, content={"status": "rejected", "error": err})

    isolated_thread_id = f"{user_id}_{session_id}"

    async def event_stream() -> AsyncIterator[str]:
        try:
            yield _sse("status", {"message": "Processing audio..."})

            try:
                transcript = await asyncio.wait_for(
                    transcribe(audio_bytes, content_type=content_type),
                    timeout=20.0,
                )
            except TimeoutError:
                yield _sse("error", {"message": "Transcription took too long. Please try again."})
                return
            except Exception as exc:
                logger.error("STT error: %s", exc)
                yield _sse("error", {"message": "Could not transcribe audio. Please try again."})
                return

            if not transcript or not transcript.strip():
                yield _sse(
                    "error",
                    {
                        "message": "Could not understand the audio. Please speak clearly and try again.",
                    },
                )
                return

            if len(transcript) > 2000:
                transcript = transcript[:2000]
                logger.warning("Transcript truncated at 2000 chars")

            yield _sse("stt_result", {"transcript": transcript})

            initial_state = {
                "messages": [HumanMessage(content=transcript)],
                # Web channel = the Clerk-authenticated owner talking to their assistant.
                "caller_role": "owner",
                "caller_name": None,
                "call_id": None,
                "chat_summary": "",
            }
            config = {"configurable": {"thread_id": isolated_thread_id, "call_id": None, "caller_e164": None}}

            try:
                final_state = await asyncio.wait_for(
                    _ainvoke_graph(initial_state, config),
                    timeout=settings.llm_turn_timeout_seconds,
                )
            except TimeoutError:
                logger.error("LLM turn exceeded %ds", settings.llm_turn_timeout_seconds)
                yield _sse("error", {"message": "The assistant is taking too long. Please try again."})
                return

            ai_messages = [m for m in final_state["messages"] if isinstance(m, AIMessage)]
            if not ai_messages:
                yield _sse("error", {"message": "The AI did not produce a response. Please try again."})
                return

            response_text = _extract_text(ai_messages[-1].content)
            if not response_text.strip():
                yield _sse("error", {"message": "The AI returned an empty response. Please try again."})
                return

            sentences = _split_sentences(response_text)

            async def _synth_one(idx: int, sentence: str):
                try:
                    tts_text = _strip_markdown_for_tts(sentence)
                    if not tts_text:
                        return idx, None
                    audio_data = await asyncio.wait_for(synthesise(tts_text), timeout=10.0)
                    return idx, base64.b64encode(audio_data).decode("utf-8")
                except Exception as exc:
                    logger.warning("TTS failed for sentence %r: %s", sentence[:60], exc)
                    return idx, None

            # Emit each text_chunk immediately; spawn TTS tasks for each sentence.
            # Audio is yielded in original order: walk results buffer, draining
            # contiguous prefix as TTS tasks complete.
            tts_tasks: list[asyncio.Task] = []
            for idx, sentence in enumerate(sentences):
                yield _sse("text_chunk", {"text": sentence})
                tts_tasks.append(asyncio.create_task(_synth_one(idx, sentence)))

            results: dict[int, str | None] = {}
            next_to_emit = 0
            for fut in asyncio.as_completed(tts_tasks):
                idx, encoded = await fut
                results[idx] = encoded
                while next_to_emit < len(sentences) and next_to_emit in results:
                    enc = results[next_to_emit]
                    if enc:
                        yield _sse("audio_chunk", {"audio": enc, "fmt": "mp3"})
                    next_to_emit += 1

            yield _sse("done", {"session_id": session_id})

        except asyncio.CancelledError:
            # Client disconnected; let the cancellation propagate so any
            # downstream tasks shut down cleanly.
            raise
        except Exception:
            logger.exception("Unhandled error during /converse stream")
            yield _sse("error", {"message": "An unexpected server error occurred. Please try again."})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
