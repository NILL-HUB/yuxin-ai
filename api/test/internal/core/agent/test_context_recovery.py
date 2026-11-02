"""模型上下文超窗的响应式压缩（reactive compaction）。

超窗不应直接判任务失败：压缩工具结果 + 按半预算裁剪后重试一次；
无法进一步压缩时才把原异常交回上层。
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage

from internal.core.agent.agents.function_call_agent import FunctionCallAgent


class _Queue:
    def __init__(self):
        self.events = []

    def publish(self, task_id, thought):
        self.events.append(thought)


class _StubAgent:
    agent_queue_manager = _Queue()
    _prompt_token_budget = staticmethod(lambda llm: 200)
    _bound_prompt_messages = staticmethod(FunctionCallAgent._bound_prompt_messages)
    _stream_llm_with_context_recovery = (
        FunctionCallAgent._stream_llm_with_context_recovery
    )
    _compact_messages_for_context_recovery = (
        FunctionCallAgent._compact_messages_for_context_recovery
    )


class _Chunk:
    def __init__(self, content: str):
        self.content = content


class _ContextExceededLLM:
    def __init__(self):
        self.calls = 0
        self.message_counts: list[int] = []

    async def astream(self, messages, **kwargs):
        self.calls += 1
        self.message_counts.append(len(messages))
        if self.calls == 1:
            raise RuntimeError("context_length_exceeded: maximum context length")
        yield _Chunk("ok")


def _messages() -> list:
    # 预算下限 4096 tokens：用足够多的长消息触发真实裁剪（不是靠改常量）
    return [SystemMessage(content="system")] + [
        HumanMessage(content="x" * 2400 + str(index)) for index in range(12)
    ]


async def _collect(agent, llm, messages):
    return [
        chunk
        async for chunk in agent._stream_llm_with_context_recovery(
            llm, messages, state={"task_id": uuid4()}
        )
    ]


def test_context_exceeded_is_compacted_and_retried_once():
    agent = _StubAgent()
    llm = _ContextExceededLLM()

    chunks = asyncio.run(_collect(agent, llm, _messages()))

    assert [chunk.content for chunk in chunks] == ["ok"]
    assert llm.calls == 2
    assert llm.message_counts[1] < llm.message_counts[0]
    assert any(
        "上下文过长" in str(thought.model_dump())
        for thought in agent.agent_queue_manager.events
    )


def test_non_context_error_is_not_retried():
    class _OtherLLM:
        def __init__(self):
            self.calls = 0

        async def astream(self, messages, **kwargs):
            self.calls += 1
            raise RuntimeError("rate limit exceeded")
            yield None

    agent = _StubAgent()
    llm = _OtherLLM()

    try:
        asyncio.run(_collect(agent, llm, _messages()))
    except RuntimeError as exc:
        assert "rate limit" in str(exc)
    else:
        raise AssertionError("非上下文错误应原样抛出")
    assert llm.calls == 1
