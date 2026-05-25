"""
edges.py
Conditional edge logic for the LangGraph state machine.
"""

from langchain_core.messages import AIMessage

from app.graph.state import AgentState


def should_use_tools(state: AgentState) -> str:
    """
    Inspects the last message in state.
    If the LLM requested tool calls → route to 'tools'.
    Otherwise the LLM has a final answer → route to END.
    """
    last_message = state["messages"][-1]

    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        return "tools"

    return "__end__"
