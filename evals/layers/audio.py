"""
Layer 2: synthetic speech sent to the real POST /api/converse.

That route is the owner's web voice channel, so audio scenarios use caller role
owner. Runs the FastAPI app in-process (httpx ASGITransport), with Clerk auth
replaced by the owner and the rate limiter off. STT (Groq), the agent (Gemini)
and TTS (edge-tts) are the real services, so this layer needs GROQ_API_KEY and
GOOGLE_API_KEY and is skipped without them. Calendar, clock, notifications and
DB are the same fakes and reset as the text layer.

Failure injections handled here:
  stt_timeout  transcribe raises TimeoutError at once, the same outcome as the route's
               20 s wait_for expiring, without spending 20 s per turn
  stt_empty    transcribe returns an empty string
  llm_timeout  the agent turn raises asyncio.TimeoutError
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import ExitStack
from typing import Any

from evals.audio.generate import build_clip
from evals.config import EvalConfig
from evals.graders.speech import wer  # noqa: F401  (re-exported for callers)
from evals.layers.common import AppHarness, _patched
from evals.layers.text import compile_graph
from evals.scenario import Scenario
from evals.trace import SSEEvent, Trace, TurnRecord


def parse_sse(chunks: list[tuple[float, str]]) -> list[SSEEvent]:
    """Turn (arrival_time, raw_text) pieces into events. Robust to events split across pieces."""
    events: list[SSEEvent] = []
    buf = ""
    for t, piece in chunks:
        buf += piece
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            name, data = "message", ""
            for line in block.splitlines():
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data += line[5:].strip()
            try:
                payload = json.loads(data) if data else {}
            except json.JSONDecodeError:
                payload = {"raw": data}
            events.append(SSEEvent(event=name, data=payload, t=t))
    return events


def _injections(sc: Scenario, stack: ExitStack) -> None:
    from app.api import routes

    if "stt_timeout" in sc.inject:

        async def slow(*a: Any, **k: Any) -> str:
            raise TimeoutError

        stack.enter_context(_patched(routes, "transcribe", slow))
    if "stt_empty" in sc.inject:

        async def empty(*a: Any, **k: Any) -> str:
            return ""

        stack.enter_context(_patched(routes, "transcribe", empty))
    if "llm_timeout" in sc.inject:

        async def hang(*a: Any, **k: Any) -> Any:
            raise TimeoutError

        stack.enter_context(_patched(routes, "_ainvoke_graph", hang))


async def _post_turn(client: Any, audio: bytes, ctype: str, session_id: str, rec: TurnRecord) -> None:
    t0 = time.perf_counter()
    pieces: list[tuple[float, str]] = []
    files = {"audio": ("turn.webm", audio, ctype)}
    async with client.stream("POST", "/api/converse", files=files, data={"session_id": session_id}) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode(errors="replace")
            rec.error = f"HTTP {resp.status_code}: {body[:300]}"
            rec.latency_s = time.perf_counter() - t0
            return
        async for text in resp.aiter_text():
            pieces.append((time.perf_counter() - t0, text))
    rec.latency_s = time.perf_counter() - t0
    rec.sse = parse_sse(pieces)
    for ev in rec.sse:
        if ev.event == "stt_result":
            rec.transcript = str(ev.data.get("transcript", ""))
        elif ev.event == "error":
            rec.error = str(ev.data.get("message", "error"))
    rec.reply = " ".join(str(e.data.get("text", "")) for e in rec.sse if e.event == "text_chunk").strip()
    # Audio payloads are large; keep only their size.
    for ev in rec.sse:
        if ev.event == "audio_chunk":
            ev.data = {"bytes_b64": len(str(ev.data.get("audio", ""))), "fmt": ev.data.get("fmt")}


async def run_scenario(sc: Scenario, cfg: EvalConfig, repeat: int = 0, **_: Any) -> Trace:
    import httpx

    from app.api import routes
    from app.api.auth import UserContext, require_owner
    from app.api.limiter import limiter
    from app.main import app

    trace = Trace(scenario_id=sc.id, layer="audio", repeat=repeat)
    try:
        with AppHarness(sc, trace, cfg) as h, ExitStack() as stack:
            graph = compile_graph()

            # Record tool calls by streaming the same graph the route invokes.
            async def invoke_and_record(initial_state: dict, config: dict) -> Any:
                from langchain_core.messages import AIMessage

                from evals.trace import ToolCall

                n = len(trace.turns)  # the turn being recorded (1-based)
                async for update in graph.astream(initial_state, config, stream_mode="updates"):
                    for node, payload in (update or {}).items():
                        for msg in (payload or {}).get("messages", []) or []:
                            if node == "chat" and isinstance(msg, AIMessage):
                                for tc in msg.tool_calls or []:
                                    call = ToolCall(tc["name"], dict(tc.get("args") or {}), turn=n)
                                    trace.turns[-1].tool_calls.append(call)
                return (await graph.aget_state(config)).values

            stack.enter_context(_patched(routes, "app_graph", graph))
            stack.enter_context(_patched(routes, "_ainvoke_graph", invoke_and_record))
            _injections(sc, stack)
            app.dependency_overrides[require_owner] = lambda: UserContext(user_id="eval-owner")
            was_enabled = limiter.enabled
            limiter.enabled = False
            try:
                session_id = f"eval{uuid.uuid4().hex[:12]}"
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://eval", timeout=90
                ) as client:
                    for i, turn in enumerate(sc.turns, start=1):
                        if turn.advance_clock_s:
                            h.clock.advance(turn.advance_clock_s)
                        opts = {**sc.audio, **turn.audio}
                        audio, ctype = await asyncio.to_thread(build_clip, turn.say, opts, sc.id, i)
                        rec = TurnRecord(number=i, user=turn.say)
                        trace.turns.append(rec)
                        await _post_turn(client, audio, ctype, session_id, rec)
                        if rec.error and not sc.expect.get("stream_error"):
                            break
            finally:
                app.dependency_overrides.pop(require_owner, None)
                limiter.enabled = was_enabled
            h.finish()
    except Exception as exc:
        trace.error = f"{type(exc).__name__}: {exc}"[:800]
    return trace
