"""
bot.py
One phone call: provider audio ⇄ Pipecat ⇄ LangGraph agent.

Pipeline:
  transport.input → VAD (Silero) → Groq Whisper STT → user turns → LangGraphProcessor
  → edge-tts → transport.output

Both speech services are free: Groq's free tier for Whisper and Microsoft Edge voices.
"""

import asyncio
import logging

from fastapi import WebSocket
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.serializers.exotel import ExotelFrameSerializer
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pipecat.turns.user_turn_processor import UserTurnProcessor

from app.config import settings
from app.db.database import SessionLocal
from app.graph.builder import app_graph
from app.services.calls import end_call, start_call
from call_service.agent_processor import LangGraphProcessor
from call_service.edge_tts_service import EdgeTTSService
from call_service.groq_stt import AutoLanguageGroqSTT

logger = logging.getLogger(__name__)

PHONE_SAMPLE_RATE = 8000


def greeting(role: str, caller_name: str | None) -> str:
    name = settings.owner_first_name or "the person you called"
    if role == "owner":
        return "Hi! What would you like to do with your calendar?"
    hello = f"Hi {caller_name.split()[0]}" if caller_name else "Hi"
    return (
        f"{hello}, you've reached {name}'s assistant. {name} can't take the call right now — how can I help?"
    )


def _serializer(provider: str, stream_id: str, call_id: str):
    if provider == "plivo":
        return PlivoFrameSerializer(stream_id, call_id)
    return ExotelFrameSerializer(stream_id, call_id)


def _open_call_sync(call_id: str, from_raw: str | None) -> tuple[int, str, str | None, str | None]:
    db = SessionLocal()
    try:
        call, role, contact = start_call(db, call_id, from_raw)
        return call.id, role, (contact.name if contact else None), call.from_e164
    finally:
        db.close()


async def open_call(call_id: str, from_raw: str | None) -> tuple[int, str, str | None, str | None]:
    """Record the call and classify the caller without blocking the audio event loop."""
    return await asyncio.to_thread(_open_call_sync, call_id, from_raw)


async def run_bot(
    websocket: WebSocket, provider: str, call_id: str, stream_id: str, from_raw: str | None
) -> None:
    call_pk, role, caller_name, caller_e164 = await open_call(call_id, from_raw)

    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=_serializer(provider, stream_id, call_id),
        ),
    )
    stt = AutoLanguageGroqSTT()
    tts = EdgeTTSService()
    agent = LangGraphProcessor(
        app_graph,
        {"configurable": {"thread_id": f"call-{call_pk}", "call_id": call_pk, "caller_e164": caller_e164}},
        # No chat_summary here: it is sent on every turn and would wipe the rolling summary.
        {"caller_role": role, "caller_name": caller_name, "call_id": call_pk},
    )
    pipeline = Pipeline(
        [
            transport.input(),
            VADProcessor(vad_analyzer=SileroVADAnalyzer()),
            stt,
            UserTurnProcessor(),
            agent,
            tts,
            transport.output(),
        ]
    )
    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=PHONE_SAMPLE_RATE, audio_out_sample_rate=PHONE_SAMPLE_RATE
        ),
    )

    @transport.event_handler("on_client_connected")
    async def _on_connected(_transport, _client):
        await agent.say(greeting(role, caller_name))

    @transport.event_handler("on_client_disconnected")
    async def _on_disconnected(_transport, _client):
        await task.cancel()

    try:
        await PipelineRunner(handle_sigint=False).run(task)
    finally:
        await agent.finish()
        db = SessionLocal()
        try:
            await end_call(db, call_pk, agent.messages)
        except Exception as exc:
            logger.error("end_call failed: %s", type(exc).__name__)
        finally:
            db.close()
