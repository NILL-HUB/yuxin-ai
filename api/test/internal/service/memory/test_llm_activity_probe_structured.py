"""结构化流式输出的归一与兜底。

历史缺陷：部分 provider 的 `with_structured_output().stream()` 返回
AIMessageChunk（JSON 文本）或半成品 Pydantic 对象，最后一个 chunk 不一定是
完整结果，导致 Conductor 访问 `.agents` 时 AttributeError，静默降级为 direct_answer。
"""
import threading
import time

from langchain_core.messages import AIMessageChunk
from pydantic import BaseModel

from internal.service.memory.llm_activity_probe import LLMActivityProbe


class _Plan(BaseModel):
    name: str


class _Structured:
    def __init__(self, chunks, invoke_result=None):
        self.chunks = chunks
        self.invoke_result = invoke_result
        self.invoke_calls = 0

    def stream(self, _prompt):
        yield from self.chunks

    def invoke(self, _prompt):
        self.invoke_calls += 1
        return self.invoke_result


def _run(monkeypatch, structured):
    # 函数内部从 structured_output 模块导入，必须替换该模块的属性
    import internal.lib.structured_output as mod

    monkeypatch.setattr(
        mod,
        "with_structured_output_fallback",
        lambda _llm, _model: structured,
    )
    return LLMActivityProbe._stream_structured(
        llm=object(),
        response_model=_Plan,
        prompt="test",
        feature_key="test",
        abort_event=threading.Event(),
        last_chunk_time=[time.time()],
    )


def test_structured_stream_parses_ai_message_chunk(monkeypatch):
    structured = _Structured(
        chunks=[AIMessageChunk(content='{"name": "from-chunk"}')],
        invoke_result=_Plan(name="from-invoke"),
    )

    result = _run(monkeypatch, structured)

    assert result == _Plan(name="from-chunk")
    assert structured.invoke_calls == 0


def test_structured_stream_falls_back_to_invoke_for_unparseable_chunk(monkeypatch):
    structured = _Structured(
        chunks=[object()],
        invoke_result=_Plan(name="from-invoke"),
    )

    result = _run(monkeypatch, structured)

    assert result == _Plan(name="from-invoke")
    assert structured.invoke_calls == 1


def test_structured_stream_accepts_complete_model(monkeypatch):
    structured = _Structured(
        chunks=[_Plan(name="complete")],
        invoke_result=_Plan(name="from-invoke"),
    )

    result = _run(monkeypatch, structured)

    assert result == _Plan(name="complete")
    assert structured.invoke_calls == 0
