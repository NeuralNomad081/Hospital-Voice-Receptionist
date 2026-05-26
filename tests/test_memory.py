"""
test_memory.py
Unit tests for the sliding-window message pruner (app/graph/memory.py).

These tests mock the LLM summariser so they run without any API keys.
"""

import uuid
from unittest.mock import MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage

from app.graph.memory import (
    KEEP_LAST_N,
    _PRUNE_THRESHOLD,
    prune_messages_node,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_exchange(index: int) -> list:
    """Return a (HumanMessage, AIMessage) pair with stable IDs."""
    return [
        HumanMessage(content=f"Patient turn {index}", id=f"human-{index}"),
        AIMessage(content=f"Receptionist reply {index}", id=f"ai-{index}"),
    ]


def _build_state(n_exchanges: int, summary: str = "") -> dict:
    """Build a fake AgentState dict with n_exchanges message pairs."""
    messages = []
    for i in range(n_exchanges):
        messages.extend(_make_exchange(i))
    return {"messages": messages, "chat_summary": summary}


# ---------------------------------------------------------------------------
# Tests: no pruning (below threshold)
# ---------------------------------------------------------------------------

class TestNoPruning:
    def test_returns_empty_dict_when_below_threshold(self):
        """Pruning should be a no-op when message count is at or below the threshold."""
        # _PRUNE_THRESHOLD = KEEP_LAST_N * 2 + PRUNE_BUFFER
        # Build a state right at the threshold boundary
        n_messages = _PRUNE_THRESHOLD  # exactly at limit — no pruning yet
        n_exchanges = n_messages // 2
        state = _build_state(n_exchanges)

        result = prune_messages_node(state)

        assert result == {}, (
            f"Expected empty dict (no pruning) for {n_messages} messages, got {result}"
        )

    def test_returns_empty_dict_for_empty_history(self):
        state = {"messages": [], "chat_summary": ""}
        assert prune_messages_node(state) == {}

    def test_returns_empty_dict_for_single_exchange(self):
        state = _build_state(1)
        assert prune_messages_node(state) == {}


# ---------------------------------------------------------------------------
# Tests: pruning fires (above threshold)
# ---------------------------------------------------------------------------

class TestPruningFires:

    @patch("app.graph.memory._summarise_messages", return_value="Mock summary text.")
    def test_removes_old_messages(self, mock_summarise):
        """When over threshold, prune_messages_node should return RemoveMessage ops."""
        # Need enough messages to exceed _PRUNE_THRESHOLD
        n_exchanges = (_PRUNE_THRESHOLD // 2) + 3  # safely above threshold
        state = _build_state(n_exchanges)

        result = prune_messages_node(state)

        assert "messages" in result, "Result should contain 'messages' key"
        remove_ops = result["messages"]
        assert len(remove_ops) > 0, "Should have at least one RemoveMessage"
        assert all(isinstance(m, RemoveMessage) for m in remove_ops), (
            "All returned messages should be RemoveMessage instances"
        )

    @patch("app.graph.memory._summarise_messages", return_value="Mock summary text.")
    def test_keeps_last_n_pairs(self, mock_summarise):
        """After pruning, the IDs removed should NOT include the most recent KEEP_LAST_N*2 messages."""
        n_exchanges = (_PRUNE_THRESHOLD // 2) + 3
        state = _build_state(n_exchanges)
        all_messages = state["messages"]

        result = prune_messages_node(state)
        removed_ids = {m.id for m in result["messages"]}

        # The last KEEP_LAST_N * 2 messages must NOT be removed
        keep_count = KEEP_LAST_N * 2
        messages_to_keep = all_messages[-keep_count:]
        for msg in messages_to_keep:
            assert msg.id not in removed_ids, (
                f"Message {msg.id} should be kept but was marked for removal"
            )

    @patch("app.graph.memory._summarise_messages", return_value="My summary.")
    def test_updates_chat_summary(self, mock_summarise):
        """The returned dict should include the new chat_summary."""
        n_exchanges = (_PRUNE_THRESHOLD // 2) + 3
        state = _build_state(n_exchanges)

        result = prune_messages_node(state)

        assert result.get("chat_summary") == "My summary.", (
            "chat_summary in result should match the summariser output"
        )

    @patch("app.graph.memory._summarise_messages", return_value="Updated summary.")
    def test_existing_summary_passed_to_summariser(self, mock_summarise):
        """When there is already a summary, it must be forwarded to _summarise_messages."""
        n_exchanges = (_PRUNE_THRESHOLD // 2) + 3
        existing = "Earlier session: patient booked with cardiology."
        state = _build_state(n_exchanges, summary=existing)

        prune_messages_node(state)

        # Confirm the existing summary was passed to the summariser
        call_args = mock_summarise.call_args
        assert call_args is not None
        _, passed_summary = call_args[0]
        assert passed_summary == existing, (
            "Existing summary must be forwarded to _summarise_messages"
        )

    @patch("app.graph.memory._summarise_messages", return_value="Summary.")
    def test_messages_without_id_are_skipped_gracefully(self, mock_summarise):
        """Messages that have no .id should be skipped without raising an exception."""
        n_exchanges = (_PRUNE_THRESHOLD // 2) + 3
        state = _build_state(n_exchanges)

        # Strip IDs from the first 2 messages to simulate the edge case
        state["messages"][0].id = None
        state["messages"][1].id = None

        # Should not raise
        result = prune_messages_node(state)
        assert "messages" in result
