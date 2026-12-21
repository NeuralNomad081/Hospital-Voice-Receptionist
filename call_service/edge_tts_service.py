"""
edge_tts_service.py
Free text-to-speech for phone calls: Microsoft Edge voices through edge-tts.

edge-tts returns MP3, so each sentence is decoded to mono 16-bit PCM at the call's
sample rate with miniaudio. The voice follows the text: Hindi for any sentence with
Devanagari in it, English otherwise (see app.services.audio_service.voice_for).
"""

from collections.abc import AsyncGenerator, AsyncIterator

import edge_tts
import miniaudio
from loguru import logger
from pipecat.frames.frames import ErrorFrame, Frame
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService
from pipecat.transcriptions.language import Language

from app.services.audio_service import voice_for


async def _mp3(text: str, voice: str) -> bytes:
    chunks = []
    async for chunk in edge_tts.Communicate(text, voice).stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)


def mp3_to_pcm(mp3: bytes, sample_rate: int) -> bytes:
    decoded = miniaudio.decode(
        mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=sample_rate
    )
    return decoded.samples.tobytes()


class EdgeTTSService(TTSService):
    def __init__(self, **kwargs):
        super().__init__(
            push_start_frame=True,
            push_stop_frames=True,
            settings=TTSSettings(model=None, voice=None, language=None),
            **kwargs,
        )

    def can_generate_metrics(self) -> bool:
        return True

    def language_to_service_language(self, language: Language) -> str | None:
        return str(language)  # the voice is picked from the text itself

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        rate = self.sample_rate or 24000
        try:
            await self.start_tts_usage_metrics(text)
            pcm = mp3_to_pcm(await _mp3(text, voice_for(text)), rate) if text.strip() else b""

            async def once() -> AsyncIterator[bytes]:
                if pcm:
                    yield pcm

            async for frame in self._stream_audio_frames_from_iterator(
                once(), in_sample_rate=rate, context_id=context_id
            ):
                await self.stop_ttfb_metrics()
                yield frame
        except Exception as exc:
            logger.error(f"{self} edge-tts failed: {type(exc).__name__}")
            yield ErrorFrame(error="Speech synthesis failed")
        finally:
            await self.stop_ttfb_metrics()


__all__ = ["EdgeTTSService", "mp3_to_pcm"]
