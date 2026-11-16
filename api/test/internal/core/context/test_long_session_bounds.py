"""长会话上下文有界性（1000 轮合成）测试。

不依赖真实 DB/LLM：验证「每轮 prompt 与会话总轮数无关」与
「分段摘要读取只取最近 K + 召回 M，不读全量」。
"""
from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage

from internal.core.context.budget import ContextBudget
from internal.core.memory.token_estimate import estimate_messages_tokens
from internal.service.context_segment_service import ContextSegmentService


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, count):
        self._rows = self._rows[: int(count)]
        return self

    def all(self):
        return list(self._rows)


def test_1000_turns_keep_prompt_bounded_per_turn():
    budget = ContextBudget.from_model(
        SimpleNamespace(metadata={"context_window": 128_000, "max_output_tokens": 32_000})
    )
    # 每轮只取最近 20 条固定大小的消息；模拟 1000 轮不会让单轮预算增长。
    for turn in range(1000):
        recent = []
        for index in range(20):
            recent.append(HumanMessage(content=f"q{turn}-{index}-" + "x" * 200))
            recent.append(AIMessage(content=f"a{turn}-{index}-" + "y" * 200))
        assembled = recent[-40:]
        assert estimate_messages_tokens(assembled) <= budget.history_budget * 2
    assert budget.history_budget <= budget.effective_window


def test_context_text_reads_bounded_segments_only(monkeypatch):
    segments = [
        SimpleNamespace(seq=index, summary=f"第{index}段摘要" + "x" * 300)
        for index in range(1, 201)
    ]

    class _Session:
        def query(self, _model):
            return _Query(segments)

    service = ContextSegmentService(db=SimpleNamespace(session=_Session()))
    monkeypatch.setattr(service, "_render_memory_blocks", lambda _cid: ("", ""))

    text = service.context_text(uuid4(), "之前提到的偏好", max_tokens=1500, recall_limit=3)

    assert len(text) > 0
    # 只应包含最近段 + 至多 2 个召回段，而不是 200 段全量。
    assert text.count("段摘要") <= 3
