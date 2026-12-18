"""
agent_processor.py
Pipecat processor that hands each caller turn to the LangGraph agent and streams
the reply back as speech, sentence by sentence.

  TranscriptionFrame       → buffered caller text
  UserStoppedSpeakingFrame → run the agent on the buffered text (if not still talking)
  InterruptionFrame        → cancel the in-flight reply immediately
  replies                  → TTSUpdateSettingsFrame (only on a language switch) + TTSSpeakFrame
"""
import asyncio
import logging

from langchain_core.messages import AIMessage, HumanMessage
from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSUpdateSettingsFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import TTSSettings
from pipecat.transcriptions.language import Language

from call_service.language import pick_tts_language, split_sentences

logger = logging.getLogger(__name__)

APOLOGY = "Sorry, I had trouble with that. Could you say it again?"


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return ""


class LangGraphProcessor(FrameProcessor):
    def __init__(self, graph, config: dict, base_state: dict, **kwargs):
        super().__init__(**kwargs)
        self._graph = graph
        self._config = config
        self._base_state = base_state
        self._buffer: list[str] = []
        self._user_speaking = False
        self._task: asyncio.Task | None = None
        self._tts_language: str | None = None
        self.messages: list = []  # transcript for the call summary

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            await self._cancel()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self._user_speaking = True
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self._user_speaking = False
            await self._maybe_start()
        elif isinstance(frame, TranscriptionFrame):
            if frame.text.strip():
                self._buffer.append(frame.text.strip())
            await self._maybe_start()
            return  # consumed: TTS must not speak the caller's words
        await self.push_frame(frame, direction)

    async def _maybe_start(self) -> None:
        if self._user_speaking or not self._buffer:
            return
        text = " ".join(self._buffer)
        self._buffer.clear()
        await self._cancel()
        self._task = asyncio.create_task(self._respond(text))

    async def _cancel(self) -> None:
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def say(self, text: str) -> None:
        """Speak fixed text (e.g. the greeting) and record it in the transcript."""
        self.messages.append(AIMessage(content=text))
        await self._speak(text)

    async def _speak(self, sentence: str) -> None:
        lang = pick_tts_language(sentence)
        if lang != self._tts_language:
            self._tts_language = lang
            await self.push_frame(TTSUpdateSettingsFrame(delta=TTSSettings(language=Language(lang))))
        await self.push_frame(TTSSpeakFrame(sentence))

    async def _respond(self, text: str) -> None:
        self.messages.append(HumanMessage(content=text))
        state = {**self._base_state, "messages": [HumanMessage(content=text)]}
        spoken: list[str] = []
        pending = ""
        try:
            async for chunk, meta in self._graph.astream(state, self._config, stream_mode="messages"):
                if meta.get("langgraph_node") != "chat":
                    continue
                pending += _text(getattr(chunk, "content", ""))
                sentences, pending = split_sentences(pending)
                for s in sentences:
                    spoken.append(s)
                    await self._speak(s)
            if pending.strip():
                spoken.append(pending.strip())
                await self._speak(pending.strip())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Agent turn failed: %s", type(exc).__name__)
            spoken.append(APOLOGY)
            await self._speak(APOLOGY)
        finally:
            if spoken:
                self.messages.append(AIMessage(content=" ".join(spoken)))
