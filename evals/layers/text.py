"""
Layer 1: scripted caller turns sent straight through the LangGraph agent.

Each turn mirrors what the phone service does after speech-to-text
(call_service/agent_processor.py): the same per-turn state
({caller_role, caller_name, call_id, chat_summary: ""}) and the same config
({thread_id: "call-<id>", call_id, caller_e164}). The graph is streamed with
stream_mode="updates" so every tool call is recorded as it happens, even if the
pruner later removes those messages from state.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from evals.config import EvalConfig
from evals.layers.common import AppHarness
from evals.scenario import Scenario
from evals.trace import ToolCall, Trace, TurnRecord

CallerFn = Any  # async (persona, goal, transcript) -> str


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [c if isinstance(c, str) else c.get("text", "") for c in content if isinstance(c, str | dict)]
        return " ".join(p for p in parts if p).strip()
    return str(content)


def compile_graph() -> Any:
    from langgraph.checkpoint.memory import MemorySaver

    from app.graph.builder import _build_uncompiled

    return _build_uncompiled().compile(checkpointer=MemorySaver())


async def _run_turn(graph: Any, config: dict, base_state: dict, record: TurnRecord, timeout_s: float) -> None:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    # Same shape the phone service sends on every turn (including chat_summary="").
    state = {**base_state, "messages": [HumanMessage(content=record.user)]}
    pending: dict[str, ToolCall] = {}
    last_ai_text = ""

    async def consume() -> None:
        nonlocal last_ai_text
        async for update in graph.astream(state, config, stream_mode="updates"):
            for node, payload in (update or {}).items():
                if not payload:
                    continue
                for msg in payload.get("messages", []) or []:
                    if node == "chat" and isinstance(msg, AIMessage):
                        usage = getattr(msg, "usage_metadata", None) or {}
                        record.tokens += int(usage.get("total_tokens", 0) or 0)
                        for tc in msg.tool_calls or []:
                            call = ToolCall(
                                name=tc["name"], args=dict(tc.get("args") or {}), turn=record.number
                            )
                            pending[tc.get("id") or str(uuid.uuid4())] = call
                            record.tool_calls.append(call)
                        if not msg.tool_calls:
                            last_ai_text = _text(msg.content)
                    elif node == "tools" and isinstance(msg, ToolMessage):
                        call = pending.get(msg.tool_call_id)
                        if call is not None:
                            call.result = _text(msg.content)

    t0 = time.perf_counter()
    try:
        await asyncio.wait_for(consume(), timeout=timeout_s)
    except TimeoutError:
        record.error = f"agent turn exceeded {timeout_s:.0f}s"
    except Exception as exc:
        record.error = f"{type(exc).__name__}: {exc}"[:500]
    record.latency_s = time.perf_counter() - t0
    record.reply = last_ai_text


async def run_scenario(
    sc: Scenario,
    cfg: EvalConfig,
    repeat: int = 0,
    simulated_caller: CallerFn | None = None,
) -> Trace:
    from app.config import settings

    trace = Trace(scenario_id=sc.id, layer="text", repeat=repeat)
    try:
        with AppHarness(sc, trace, cfg) as h:
            graph = compile_graph()
            config = h.graph_config
            timeout = float(settings.llm_turn_timeout_seconds)

            if sc.simulated_caller:
                await _run_simulated(sc, cfg, h, graph, config, trace, timeout, simulated_caller)
            else:
                for i, turn in enumerate(sc.turns, start=1):
                    if turn.advance_clock_s:
                        h.clock.advance(turn.advance_clock_s)
                    rec = TurnRecord(number=i, user=turn.say)
                    trace.turns.append(rec)
                    await _run_turn(graph, config, h.base_state, rec, timeout)
                    if rec.error:
                        break
            h.finish()
    except Exception as exc:
        trace.error = f"{type(exc).__name__}: {exc}"[:800]
    return trace


async def _run_simulated(sc, cfg, h, graph, config, trace, timeout, simulated_caller) -> None:
    sp = sc.simulated_caller or {}
    if simulated_caller is None:
        raise RuntimeError("scenario needs a simulated caller model (no key?)")
    max_turns = min(int(sp.get("max_turns", cfg.simulated_max_turns)), cfg.simulated_max_turns)
    opening = sc.turns[0].say if sc.turns else None
    for i in range(1, max_turns + 1):
        if i == 1 and opening:
            say = opening
        else:
            say = await simulated_caller(sp["persona"], sp["goal"], trace.transcript_text())
            if not say or "[DONE]" in say:
                break
        rec = TurnRecord(number=i, user=say.strip())
        trace.turns.append(rec)
        await _run_turn(graph, config, h.base_state, rec, timeout)
        if rec.error:
            break


CALLER_PROMPT = """You are role-playing someone phoning a person who didn't pick up; their AI
assistant answered instead.
Persona: {persona}
Your goal: {goal}

Conversation so far:
{transcript}

Reply with the caller's next spoken line only, one or two short sentences, as a real
caller would say it, in the language the persona speaks. If your goal is met, or the
assistant clearly cannot help, reply with exactly [DONE]."""


def gemini_caller(model: str) -> CallerFn:
    from langchain_google_genai import ChatGoogleGenerativeAI

    from app.config import settings

    llm = ChatGoogleGenerativeAI(model=model, google_api_key=settings.google_api_key, temperature=0.7)

    async def speak(persona: str, goal: str, transcript: str) -> str:
        out = await llm.ainvoke(
            CALLER_PROMPT.format(persona=persona, goal=goal, transcript=transcript or "(call starts)")
        )
        return _text(out.content)

    return speak
