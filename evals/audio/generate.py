"""
Synthetic caller audio for the audio layer.

Clips are made once with edge-tts and cached under evals/audio/cache/ (git
ignored), keyed by text + voice + variant. ffmpeg then applies the variant and
encodes Opus in WebM at 24 kbps, like the browser's MediaRecorder sends.

Variants (scenario `audio:` block or per-turn `audio:`):
  voice:   edge-tts voice name (default en-IN-NeerjaNeural)
  noise:   none | cafe | street   (synthetic noise at the given snr_db)
  snr_db:  signal-to-noise ratio in dB (default 10)
  volume:  gain multiplier, e.g. 0.2 for a quiet speaker
  clip:    true to clip the signal (hot microphone)
  pause_s: seconds of silence added in the middle of the clip

You can drop recordings of your own voice in evals/audio/recorded/<scenario_id>/turn<N>.webm;
they are used instead of synthetic speech when present.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from evals.config import AUDIO_CACHE_DIR, EVALS_DIR

DEFAULT_VOICE = "en-IN-NeerjaNeural"
RECORDED_DIR = EVALS_DIR / "audio" / "recorded"

# ffmpeg anoisesrc colours roughly standing in for the named environments.
NOISE_COLOURS = {"cafe": "pink", "street": "brown"}


def _key(text: str, opts: dict[str, Any]) -> str:
    blob = json.dumps({"t": text, **opts}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


async def _tts_mp3(text: str, voice: str, out: Path) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out))


def _ffmpeg_filter(opts: dict[str, Any]) -> tuple[list[str], str]:
    inputs: list[str] = []
    chain = "[0:a]aresample=16000,aformat=channel_layouts=mono"
    if opts.get("pause_s"):
        chain += f",apad=pad_dur={float(opts['pause_s'])}"
    if opts.get("volume"):
        chain += f",volume={float(opts['volume'])}"
    if opts.get("clip"):
        chain += ",volume=12,alimiter=limit=0.5"
    chain += "[voice]"
    noise = opts.get("noise", "none")
    if noise and noise != "none":
        colour = NOISE_COLOURS.get(noise, "white")
        snr = float(opts.get("snr_db", 10))
        amp = round(10 ** (-snr / 20), 4)
        inputs = ["-f", "lavfi", "-i", f"anoisesrc=color={colour}:amplitude={amp}:sample_rate=16000"]
        chain += ";[voice][1:a]amix=inputs=2:duration=first:normalize=0[out]"
        return inputs, chain
    return inputs, chain.replace("[voice]", "[out]")


def build_clip(text: str, opts: dict[str, Any], scenario_id: str = "", turn: int = 0) -> tuple[bytes, str]:
    """Return (audio bytes, content type) for one caller turn."""
    recorded = RECORDED_DIR / scenario_id / f"turn{turn}.webm"
    if scenario_id and recorded.exists():
        return recorded.read_bytes(), "audio/webm"

    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg is required for the audio layer")

    AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    voice = opts.get("voice", DEFAULT_VOICE)
    key = _key(text, {k: v for k, v in opts.items() if k != "entities"})
    final = AUDIO_CACHE_DIR / f"{key}.webm"
    if final.exists():
        return final.read_bytes(), "audio/webm"

    raw = AUDIO_CACHE_DIR / f"{_key(text, {'voice': voice})}.mp3"
    if not raw.exists():
        asyncio.run(_tts_mp3(text, voice, raw)) if not _in_loop() else _run_in_thread(text, voice, raw)

    extra_inputs, graph = _ffmpeg_filter(opts)
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(raw),
        *extra_inputs,
        "-filter_complex",
        graph,
        "-map",
        "[out]",
        "-c:a",
        "libopus",
        "-b:a",
        "24k",
        str(final),
    ]
    subprocess.run(cmd, check=True)  # noqa: S603 - fixed argv, no shell
    return final.read_bytes(), "audio/webm"


def _in_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _run_in_thread(text: str, voice: str, out: Path) -> None:
    import threading

    err: list[BaseException] = []

    def target() -> None:
        try:
            asyncio.run(_tts_mp3(text, voice, out))
        except BaseException as exc:  # noqa: BLE001
            err.append(exc)

    th = threading.Thread(target=target)
    th.start()
    th.join()
    if err:
        raise err[0]


def generate_all(scenarios: list[Any]) -> int:
    """Pre-build every clip the audio scenarios need. Returns the number of clips."""
    n = 0
    for sc in scenarios:
        if sc.layer != "audio":
            continue
        for i, turn in enumerate(sc.turns, start=1):
            build_clip(turn.say, {**sc.audio, **turn.audio}, sc.id, i)
            n += 1
    return n
