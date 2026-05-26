"""
builder.py
Assembles and compiles the LangGraph StateGraph.

Graph topology:
    START → prune → chat → [should_use_tools] → tools → prune (loop back via chat)
                                               ↘ END

The 'prune' node runs before every LLM call to enforce the sliding-window
context limit. When the message history exceeds the threshold it evicts the
oldest messages (via RemoveMessage) and stores a rolling LLM-generated summary
in state["chat_summary"] so context is never silently lost.
"""

import logging

from langgraph.graph import END, START, StateGraph

from app.graph.edges import should_use_tools
from app.graph.memory import prune_messages_node
from app.graph.nodes import chat_node, tool_node
from app.graph.state import AgentState

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Build & compile the graph (done once at module import time)
# ---------------------------------------------------------------------------

_builder = StateGraph(AgentState)

# Register nodes
_builder.add_node("prune", prune_messages_node)
_builder.add_node("chat", chat_node)
_builder.add_node("tools", tool_node)

# Entry point: always prune before the first LLM call
_builder.add_edge(START, "prune")
_builder.add_edge("prune", "chat")

# After the chat node, decide: call tools or end
_builder.add_conditional_edges(
    "chat",
    should_use_tools,
    {"tools": "tools", "__end__": END},
)

# After tool execution, prune again before returning to the chat node
_builder.add_edge("tools", "prune")

# Compile with an in-memory checkpointer (swap for AsyncRedisSaver in prod)
from langgraph.checkpoint.memory import MemorySaver

_checkpointer = MemorySaver()
app_graph = _builder.compile(checkpointer=_checkpointer)

logger.info("LangGraph compiled successfully (with message pruning).")
