import asyncio

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from pipecat.frames.frames import TTSSpeakFrame, TTSUpdateSettingsFrame

from call_service.agent_processor import LangGraphProcessor


class FakeGraph:
    def __init__(self, chunks, delay=0.0):
        self.chunks, self.delay, self.inputs = chunks, delay, []

    async def astream(self, inp, config, stream_mode):
        self.inputs.append(inp)
        for c in self.chunks:
            await asyncio.sleep(self.delay)
            yield AIMessageChunk(content=c), {"langgraph_node": "chat"}
        yield AIMessageChunk(content="tool noise"), {"langgraph_node": "tools"}


def _proc(graph):
    proc = LangGraphProcessor(graph, {"configurable": {"thread_id": "t"}}, {"caller_role": "unknown"})
    pushed = []

    async def record(frame, direction=None):
        pushed.append(frame)

    proc.push_frame = record
    return proc, pushed


def test_processor_streams_sentences():
    graph = FakeGraph(["Sure. ", "कल 3 बजे", " ठीक है।"])
    proc, pushed = _proc(graph)
    asyncio.run(proc._respond("kal free ho?"))
    speaks = [f.text for f in pushed if isinstance(f, TTSSpeakFrame)]
    assert speaks == ["Sure.", "कल 3 बजे ठीक है।"]
    langs = [str(f.delta.language) for f in pushed if isinstance(f, TTSUpdateSettingsFrame)]
    assert langs == ["en-IN", "hi-IN"]
    assert graph.inputs[0]["caller_role"] == "unknown"
    assert isinstance(proc.messages[0], HumanMessage)
    assert isinstance(proc.messages[1], AIMessage)
    assert "tool noise" not in proc.messages[1].content


def test_processor_cancels_on_interruption():
    graph = FakeGraph(["One. ", "Two. ", "Three. "], delay=0.05)
    proc, pushed = _proc(graph)

    async def scenario():
        proc._task = asyncio.create_task(proc._respond("hello"))
        await asyncio.sleep(0.08)
        await proc._cancel()
        count = len(pushed)
        await asyncio.sleep(0.2)
        return count

    count = asyncio.run(scenario())
    assert len(pushed) == count
    assert proc._task is None
    assert [f.text for f in pushed if isinstance(f, TTSSpeakFrame)] == ["One."]
