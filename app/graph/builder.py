"""
builder.py
Assembles and compiles the LangGraph StateGraph.

Graph topology:
    START → chat_node → [should_use_tools] → tool_node → chat_node (loop back)
                                           ↘ END
"""

import logging

from langgraph.graph import END, START, StateGraph

from app.graph.edges import should_use_tools
from app.graph.nodes import chat_node, tool_node
from app.graph.state import AgentState

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Build & compile the graph (done once at module import time)
# ---------------------------------------------------------------------------

_builder = StateGraph(AgentState)

# Register nodes
_builder.add_node("chat", chat_node)
_builder.add_node("tools", tool_node)

# Entry point
_builder.add_edge(START, "chat")

# After the chat node, decide: call tools or end
_builder.add_conditional_edges(
    "chat",
    should_use_tools,
    {"tools": "tools", "__end__": END},
)

# After tool execution, always return to the chat node for the next LLM step
_builder.add_edge("tools", "chat")

# Compile with an in-memory checkpointer (swap for AsyncRedisSaver in prod)
from langgraph.checkpoint.memory import MemorySaver

_checkpointer = MemorySaver()
app_graph = _builder.compile(checkpointer=_checkpointer)

logger.info("LangGraph compiled successfully.")
