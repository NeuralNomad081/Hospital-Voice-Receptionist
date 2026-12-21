"""
groq_stt.py
Free speech-to-text for phone calls: Groq's hosted Whisper.

Pipecat's GroqSTTService always sends a language. With STT_LANGUAGE empty this one
leaves it out, so Whisper detects it per utterance, which suits callers who switch
between Hindi and English. The prompt nudges Whisper towards the script convention
the agent uses: Hindi words in Devanagari, English words in Latin.
"""

from pipecat.services.groq.stt import GroqSTTService
from pipecat.services.whisper.base_stt import Transcription

from app.config import settings

MIXED_SCRIPT_PROMPT = "नमस्ते, I'd like to book a meeting कल सुबह, please."


class AutoLanguageGroqSTT(GroqSTTService):
    def __init__(self, **kwargs):
        lang = settings.stt_language.strip()
        super().__init__(
            api_key=settings.groq_api_key,
            base_url=settings.groq_api_base,
            settings=GroqSTTService.Settings(
                model=settings.groq_stt_model,
                language=lang or "auto",  # placeholder; "auto" is never sent
                prompt=MIXED_SCRIPT_PROMPT,
                temperature=0.0,
            ),
            **kwargs,
        )
        self._auto_language = not lang

    async def _transcribe(self, audio: bytes) -> Transcription:
        if not self._auto_language:
            return await super()._transcribe(audio)
        return await self._client.audio.transcriptions.create(
            file=("audio.wav", audio, "audio/wav"),
            model=self._settings.model,
            response_format="verbose_json" if self._include_prob_metrics else "json",
            prompt=self._settings.prompt,
            temperature=self._settings.temperature,
        )
