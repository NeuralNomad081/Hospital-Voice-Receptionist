"""
agent_processor.py
Pipecat processor that hands each caller turn to the LangGraph agent and streams
the reply back as speech, sentence by sentence.

  TranscriptionFrame       → buffered caller text
  UserStoppedSpeakingFrame → run the agent on the buffered text (if not still talking)
  InterruptionFrame        → stop speaking the in-flight reply at once. The agent run
                             itself is never cancelled: a run cut mid-tool would leave a
                             tool call with no result in the checkpoint and break the
                             next turn. It finishes silently; the next turn waits for it.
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
        self._active_turn = 0  # replies from older turns are not spoken
        self._tts_language: str | None = None
        self.messages: list = []  # transcript for the call summary

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            self._interrupt()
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
        await self._start_turn(text)

    async def _start_turn(self, text: str) -> None:
        self._active_turn += 1
        turn = self._active_turn
        previous = self._task

        async def run():
            if previous is not None:
                try:
                    await previous
                except Exception:  # noqa: S110 - _respond already logged it
                    pass
            await self._respond(text, turn)

        self._task = asyncio.create_task(run())

    def _interrupt(self) -> None:
        self._active_turn += 1

    async def finish(self, timeout: float = 30.0) -> None:
        """At hang-up: let the in-flight run (maybe mid-booking) complete, within a bound."""
        task = self._task
        if task is None or task.done():
            return
        self._interrupt()  # nobody is listening any more
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except TimeoutError:
            logger.warning("Agent run still busy at hang-up; cancelling")
            task.cancel()
        except Exception as exc:
            logger.error("Agent run failed at hang-up: %s", type(exc).__name__)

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

    async def _respond(self, text: str, turn: int) -> None:
        self.messages.append(HumanMessage(content=text))
        state = {**self._base_state, "messages": [HumanMessage(content=text)]}
        spoken: list[str] = []
        pending = ""

        async def speak(sentence: str) -> None:
            if turn == self._active_turn:  # interrupted turns run on, silently
                spoken.append(sentence)
                await self._speak(sentence)

        try:
            async for chunk, meta in self._graph.astream(state, self._config, stream_mode="messages"):
                if meta.get("langgraph_node") != "chat":
                    continue
                pending += _text(getattr(chunk, "content", ""))
                sentences, pending = split_sentences(pending)
                for s in sentences:
                    await speak(s)
            if pending.strip():
                await speak(pending.strip())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Agent turn failed: %s", type(exc).__name__)
            await speak(APOLOGY)
        finally:
            if spoken:
                self.messages.append(AIMessage(content=" ".join(spoken)))
