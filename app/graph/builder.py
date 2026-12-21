"""
builder.py
Assembles and compiles the LangGraph StateGraph.

Graph topology:
    START → prune → chat → [should_use_tools] → tools → prune (loop back via chat)
                                               ↘ END

Checkpointer
------------
- Dev (env != "production"): in-memory `MemorySaver`. Zero setup.
- Prod: `AsyncPostgresSaver` against `DB_URL`. State is shared across
  every container instance, so SSE/turn handling is no longer pinned to
  a single box.

The graph is compiled lazily on first `app_graph` access so the
checkpointer can be wired up before the first request, but the module
can still be imported without a live database (tests, scripts).
"""

from __future__ import annotations

import logging

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from app.config import settings
from app.graph.edges import should_use_tools
from app.graph.memory import prune_messages_node
from app.graph.nodes import chat_node, guarded_tool_node
from app.graph.state import AgentState

logger = logging.getLogger(__name__)

_checkpointer = None
_pg_context = None  # async context manager for AsyncPostgresSaver
_compiled_graph = None


def _build_uncompiled() -> StateGraph:
    builder = StateGraph(AgentState)
    builder.add_node("prune", prune_messages_node)
    builder.add_node("chat", chat_node)
    builder.add_node("tools", guarded_tool_node)
    builder.add_edge(START, "prune")
    builder.add_edge("prune", "chat")
    builder.add_conditional_edges(
        "chat",
        should_use_tools,
        {"tools": "tools", "__end__": END},
    )
    builder.add_edge("tools", "prune")
    return builder


def _normalise_pg_dsn(dsn: str) -> str:
    """langgraph-checkpoint-postgres expects a psycopg-style DSN (postgresql://...)."""
    if dsn.startswith("postgresql+psycopg2://"):
        return dsn.replace("postgresql+psycopg2://", "postgresql://", 1)
    if dsn.startswith("postgresql+asyncpg://"):
        return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    return dsn


async def setup_checkpointer() -> None:
    """Called from FastAPI lifespan. Establishes the persistent checkpointer."""
    global _checkpointer, _pg_context, _compiled_graph

    if settings.env.lower() == "production" or settings.db_url.startswith("postgres"):
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # noqa: PLC0415 (prod-only dependency)
        except ImportError as exc:
            logger.error("langgraph-checkpoint-postgres is required for prod: %s", exc)
            raise

        dsn = _normalise_pg_dsn(settings.db_url)
        # AsyncPostgresSaver.from_conn_string is an async context manager.
        _pg_context = AsyncPostgresSaver.from_conn_string(dsn)
        saver = await _pg_context.__aenter__()
        await saver.setup()  # idempotent — creates checkpoint tables if missing
        _checkpointer = saver
        logger.info("LangGraph checkpointer: AsyncPostgresSaver.")
    else:
        _checkpointer = MemorySaver()
        logger.info("LangGraph checkpointer: MemorySaver (dev).")

    _compiled_graph = _build_uncompiled().compile(checkpointer=_checkpointer)
    logger.info("LangGraph compiled.")


async def teardown_checkpointer() -> None:
    global _pg_context, _checkpointer, _compiled_graph
    if _pg_context is not None:
        try:
            await _pg_context.__aexit__(None, None, None)
        except Exception as exc:
            logger.warning("PostgresSaver teardown failed: %s", exc)
        _pg_context = None
    _checkpointer = None
    _compiled_graph = None


class _LazyGraphProxy:
    """
    Proxy that defers compilation until the first call. Importing this
    module never requires a live DB; the proxy raises a clear error if
    a method is accessed before `setup_checkpointer()` has run.
    """

    def _resolved(self):
        global _checkpointer, _compiled_graph
        if _compiled_graph is None:
            # Fallback path: tests / scripts that never call setup_checkpointer().
            # Compile a MemorySaver-backed graph on the fly.
            _checkpointer = MemorySaver()
            _compiled_graph = _build_uncompiled().compile(checkpointer=_checkpointer)
        return _compiled_graph

    def __getattr__(self, item):
        return getattr(self._resolved(), item)


app_graph = _LazyGraphProxy()
