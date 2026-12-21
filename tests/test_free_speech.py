"""Free phone speech: edge-tts voices and Groq Whisper with auto-detected language."""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.audio_service import voice_for  # noqa: E402
from call_service import edge_tts_service, groq_stt  # noqa: E402


def test_voice_follows_the_script(monkeypatch):
    monkeypatch.setattr(settings, "edge_tts_voice", "en-voice")
    monkeypatch.setattr(settings, "edge_tts_voice_hi", "hi-voice")
    assert voice_for("Your meeting is at 3 PM.") == "en-voice"
    assert voice_for("ठीक है, कल 3 बजे.") == "hi-voice"


def _run(service, text):
    async def go():
        return [f async for f in service.run_tts(text, "ctx1")]

    return asyncio.run(go())


def test_edge_tts_yields_pcm_audio(monkeypatch):
    seen = {}

    async def fake_mp3(text, voice):
        seen["voice"] = voice
        return b"MP3"

    monkeypatch.setattr(edge_tts_service, "_mp3", fake_mp3)
    monkeypatch.setattr(edge_tts_service, "mp3_to_pcm", lambda mp3, rate: b"\x01\x00" * 800)
    monkeypatch.setattr(settings, "edge_tts_voice_hi", "hi-voice")
    svc = edge_tts_service.EdgeTTSService(sample_rate=8000)
    frames = _run(svc, "नमस्ते")
    audio = [f for f in frames if isinstance(f, TTSAudioRawFrame)]
    assert audio and sum(len(f.audio) for f in audio) == 1600
    assert seen["voice"] == "hi-voice"


def test_edge_tts_failure_is_an_error_frame(monkeypatch):
    async def boom(text, voice):
        raise RuntimeError("network")

    monkeypatch.setattr(edge_tts_service, "_mp3", boom)
    frames = _run(edge_tts_service.EdgeTTSService(sample_rate=8000), "hello")
    assert any(isinstance(f, ErrorFrame) for f in frames)


class _FakeTranscriptions:
    def __init__(self):
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(text="hi")


def _stt(monkeypatch, lang):
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(settings, "stt_language", lang)
    stt = groq_stt.AutoLanguageGroqSTT()
    fake = _FakeTranscriptions()
    stt._client = SimpleNamespace(audio=SimpleNamespace(transcriptions=fake))
    asyncio.run(stt._transcribe(b"WAV"))
    return fake.kwargs


def test_stt_auto_detects_language_when_unset(monkeypatch):
    kwargs = _stt(monkeypatch, "")
    assert "language" not in kwargs
    assert kwargs["prompt"] == groq_stt.MIXED_SCRIPT_PROMPT


def test_stt_uses_a_set_language(monkeypatch):
    assert _stt(monkeypatch, "hi")["language"] == "hi"
