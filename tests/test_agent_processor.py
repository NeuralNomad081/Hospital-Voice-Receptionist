import asyncio

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from pipecat.frames.frames import TTSSpeakFrame, TTSUpdateSettingsFrame

from call_service.agent_processor import LangGraphProcessor


class FakeGraph:
    def __init__(self, chunks, delay=0.0):
        self.chunks, self.delay, self.inputs = chunks, delay, []
        self.running = 0
        self.max_running = 0
        self.finished = 0

    async def astream(self, inp, config, stream_mode):
        self.inputs.append(inp)
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        try:
            for c in self.chunks:
                await asyncio.sleep(self.delay)
                yield AIMessageChunk(content=c), {"langgraph_node": "chat"}
            yield AIMessageChunk(content="tool noise"), {"langgraph_node": "tools"}
            self.finished += 1
        finally:
            self.running -= 1


def _proc(graph):
    proc = LangGraphProcessor(graph, {"configurable": {"thread_id": "t"}}, {"caller_role": "unknown"})
    pushed = []

    async def record(frame, direction=None):
        pushed.append(frame)

    proc.push_frame = record
    return proc, pushed


def _speaks(pushed):
    return [f.text for f in pushed if isinstance(f, TTSSpeakFrame)]


def test_processor_streams_sentences():
    graph = FakeGraph(["Sure. ", "कल 3 बजे", " ठीक है।"])
    proc, pushed = _proc(graph)

    async def run():
        await proc._start_turn("kal free ho?")
        await proc._task

    asyncio.run(run())
    assert _speaks(pushed) == ["Sure.", "कल 3 बजे ठीक है।"]
    langs = [str(f.delta.language) for f in pushed if isinstance(f, TTSUpdateSettingsFrame)]
    assert langs == ["en-IN", "hi-IN"]
    assert graph.inputs[0]["caller_role"] == "unknown"
    assert isinstance(proc.messages[0], HumanMessage)
    assert isinstance(proc.messages[1], AIMessage)
    assert "tool noise" not in proc.messages[1].content


def test_interruption_silences_but_lets_the_run_finish():
    graph = FakeGraph(["One. ", "Two. ", "Three. "], delay=0.05)
    proc, pushed = _proc(graph)

    async def scenario():
        await proc._start_turn("hello")
        await asyncio.sleep(0.08)
        proc._interrupt()
        await proc._task

    asyncio.run(scenario())
    assert _speaks(pushed) == ["One."]
    assert graph.finished == 1  # the agent run (and any tool call) completed: no orphaned tool_calls
    assert proc.messages[-1].content == "One."


def test_next_turn_waits_for_the_previous_run():
    graph = FakeGraph(["Okay. "], delay=0.05)
    proc, pushed = _proc(graph)

    async def scenario():
        await proc._start_turn("first")
        await asyncio.sleep(0.01)
        proc._interrupt()
        await proc._start_turn("second")
        await proc._task

    asyncio.run(scenario())
    assert graph.max_running == 1
    assert [i["messages"][0].content for i in graph.inputs] == ["first", "second"]
    assert _speaks(pushed) == ["Okay."]


def test_finish_waits_for_the_run_then_gives_up():
    graph = FakeGraph(["Done. "], delay=0.05)
    proc, _ = _proc(graph)

    async def scenario():
        await proc._start_turn("book it")
        await proc.finish(timeout=1)
        assert graph.finished == 1
        slow = FakeGraph(["Late. "], delay=5)
        proc._graph = slow
        await proc._start_turn("again")
        await proc.finish(timeout=0.05)  # returns instead of hanging the teardown
        return slow

    slow = asyncio.run(scenario())
    assert slow.finished == 0
