"""
session_store.py
In-memory, async-safe store mapping session_id → conversation message history.
For production, swap the dict for a Redis-backed checkpointer in LangGraph.
"""

import asyncio
from typing import Any

_store: dict[str, list[Any]] = {}
_lock = asyncio.Lock()


async def get_history(session_id: str) -> list[Any]:
    """Returns the message history for a session (empty list if new)."""
    async with _lock:
        return list(_store.get(session_id, []))


async def save_history(session_id: str, messages: list[Any]) -> None:
    """Persists the updated message history for a session."""
    async with _lock:
        _store[session_id] = list(messages)


async def clear_session(session_id: str) -> None:
    """Removes all history for a session."""
    async with _lock:
        _store.pop(session_id, None)
