"""
memory.py
Sliding-window message pruner for the Voice Receptionist LangGraph.

Strategy: "Keep N + summarise"
  • Always keep the last KEEP_LAST_N * 2 messages (human + AI pairs) in full.
  • When the window overflows, evict the oldest messages via RemoveMessage.
  • Summarise the evicted messages with a lightweight LLM call so the LLM
    retains key context (caller name, times booked, etc.) without
    re-reading every old token.
  • The summary is stored in state["chat_summary"] and prepended by chat_node
    as a context hint on every subsequent turn.

Pruning fires when:
  len(non-system messages) > KEEP_LAST_N * 2 + PRUNE_BUFFER

This gives headroom so pruning doesn't fire on every single turn.
"""

import logging
from typing import Any

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_google_genai import ChatGoogleGenerativeAI

from app.config import settings
from app.graph.state import AgentState

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tuning constants
# ---------------------------------------------------------------------------

# Number of complete exchange pairs (Human + AI) to keep in the raw context.
KEEP_LAST_N: int = 4

# Extra buffer messages before pruning fires (prevents pruning every single turn).
PRUNE_BUFFER: int = 4

# Soft limit: total non-system messages that triggers pruning.
_PRUNE_THRESHOLD: int = KEEP_LAST_N * 2 + PRUNE_BUFFER

# ---------------------------------------------------------------------------
# Summary LLM (lightweight — no tools needed, low temperature)
# ---------------------------------------------------------------------------

_summary_llm = ChatGoogleGenerativeAI(
    model=settings.llm_model,
    google_api_key=settings.google_api_key,
    temperature=0.1,
)

_SUMMARISE_PROMPT = (
    "You are a personal assistant's note-taker. The following is the beginning of a "
    "phone conversation that has been scrolled out of the active context window.\n\n"
    "Produce a concise bullet-point summary (5 bullets max) of:\n"
    "  • The caller's name, who they are, and why they called\n"
    "  • Any times offered, booked, requested, rescheduled, or cancelled\n"
    "  • Any email address or Google Calendar Event IDs mentioned\n"
    "  • Any key questions asked and answered\n"
    "  • Any pending actions or open questions\n\n"
    "Be factual and brief. Do NOT include filler phrases like 'The conversation showed…'.\n\n"
    "CONVERSATION TO SUMMARISE:\n"
)


def _summarise_messages(messages: list, existing_summary: str) -> str:
    """
    Call the LLM to produce a plain-text summary of `messages`.
    If there is already an existing summary, it is prepended so each new
    summary builds on top of the last (progressive summarisation).
    """
    # Build a readable transcript from the messages
    transcript_parts: list[str] = []

    if existing_summary:
        transcript_parts.append(f"[Earlier summary]\n{existing_summary}\n")

    for msg in messages:
        if isinstance(msg, HumanMessage):
            transcript_parts.append(f"Patient: {msg.content}")
        elif isinstance(msg, AIMessage):
            # Extract plain text (AIMessage.content can be list of parts)
            content = msg.content
            if isinstance(content, list):
                text = " ".join(
                    p.get("text", "") if isinstance(p, dict) else str(p)
                    for p in content
                ).strip()
            else:
                text = str(content)
            transcript_parts.append(f"Receptionist: {text}")
        # ToolMessages are skipped intentionally — tool results are reflected
        # in the AIMessage that follows them.

    transcript = "\n".join(transcript_parts)
    prompt = _SUMMARISE_PROMPT + transcript

    try:
        response = _summary_llm.invoke([HumanMessage(content=prompt)])
        summary_text = (
            response.content
            if isinstance(response.content, str)
            else " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p)
                for p in response.content
            ).strip()
        )
        logger.info("[prune_node] Generated summary (%d chars)", len(summary_text))
        return summary_text
    except Exception as exc:
        logger.warning("[prune_node] Summary LLM call failed: %s", exc)
        # Fall back to a plain concatenation so we don't lose data silently
        return existing_summary + "\n" + transcript[:500] if existing_summary else transcript[:500]


# ---------------------------------------------------------------------------
# Prune node
# ---------------------------------------------------------------------------

def prune_messages_node(state: AgentState) -> dict[str, Any]:
    """
    LangGraph node: evict old messages beyond the sliding window.

    Returns:
      - If pruning is NOT needed: an empty dict (no state change).
      - If pruning IS needed:
          {
            "messages":      [RemoveMessage(id=...), ...],  # evict old messages
            "chat_summary":  "<updated rolling summary>",
          }

    The `add_messages` reducer in AgentState interprets RemoveMessage entries
    as deletions keyed by message ID, so this is a clean, non-destructive update.
    """
    all_messages: list = state["messages"]
    existing_summary: str = state.get("chat_summary", "")

    # Filter out SystemMessages — they are rebuilt fresh each turn and not
    # stored in the checkpoint, so they should never appear here. But guard anyway.
    non_system = [m for m in all_messages if not isinstance(m, SystemMessage)]

    if len(non_system) <= _PRUNE_THRESHOLD:
        # Nothing to prune yet
        logger.debug(
            "[prune_node] %d messages — below threshold %d, no pruning.",
            len(non_system),
            _PRUNE_THRESHOLD,
        )
        return {}

    # ── Decide the split point ───────────────────────────────────────────────
    # We want to keep approximately KEEP_LAST_N * 2 messages. 
    keep_count = KEEP_LAST_N * 2
    split_index = max(0, len(non_system) - keep_count)

    # Gemini's API enforces strict alternating turns. If we split the history in the
    # middle of a tool call sequence (e.g., leaving a ToolMessage without its preceding 
    # AIMessage with tool_calls, or starting the sequence with an AIMessage instead of Human),
    # Gemini throws a 400 Invalid Argument.
    # To fix this, we walk forward from the target split index until we hit a HumanMessage.
    while split_index < len(non_system):
        if isinstance(non_system[split_index], HumanMessage):
            break
        split_index += 1

    to_evict = non_system[:split_index]          # oldest messages → summarise + remove

    if not to_evict:
        logger.debug("[prune_node] Could not find a safe HumanMessage boundary to prune.")
        return {}

    logger.info(
        "[prune_node] Pruning %d messages (keeping %d). Threshold=%d.",
        len(to_evict),
        len(non_system) - split_index,
        _PRUNE_THRESHOLD,
    )

    # ── Summarise the evicted messages ───────────────────────────────────────
    new_summary = _summarise_messages(to_evict, existing_summary)

    # ── Build RemoveMessage list ─────────────────────────────────────────────
    # RemoveMessage needs the message's .id attribute (set by LangGraph's
    # add_messages reducer when the message was first appended).
    remove_ops = []
    for msg in to_evict:
        if hasattr(msg, "id") and msg.id:
            remove_ops.append(RemoveMessage(id=msg.id))
        else:
            logger.warning(
                "[prune_node] Message has no .id — cannot remove cleanly: %s",
                type(msg).__name__,
            )

    return {
        "messages": remove_ops,
        "chat_summary": new_summary,
    }
