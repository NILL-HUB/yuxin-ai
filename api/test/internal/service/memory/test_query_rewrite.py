"""多查询召回（查询改写并集）的回归测试。

守住三条语义：
1. **并集只做加法**：附加查询带来的候选按 memory_id 合并，不覆盖/不重排原候选；
2. **失败必须退回单查询**：改写超时/空/原句相同/模型未绑定都不影响召回；
3. **改写不得绕过相关性门槛**：附加查询带回来的无关候选仍被 rerank 下限滤掉。
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from internal.model.memory_models import RetrievalOptions, RetrievalResult
from internal.service.memory.query_rewriter import MemoryQueryRewriter
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.retriever import MemoryRetriever

OWNER = str(uuid4())


def _result(memory_id: str, content: str, score: float = 0.5) -> RetrievalResult:
    return RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=score,
        source="hybrid",
        timestamp=datetime.now(UTC),
        metadata={},
    )


# =========================================================
# 1. 并集合并
# =========================================================


def test_retrieve_unions_extra_query_candidates(monkeypatch):
    """级联：原查询**没有像样命中**（这里为空）时才用改写查询补候选。"""
    calls: list[str] = []

    def _fake_deep(self, query, owner_key, options):
        calls.append(query)
        if query == "改写后的查询":
            return [_result("m-habit", "我每周六早上去镇上赶集", 0.5)]
        return []

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    # 关掉真实 rerank：本用例只验证并集，不依赖外部模型服务
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("你固定哪天出门采买", OWNER)

    results = retriever.retrieve(
        "你固定哪天出门采买",
        OWNER,
        RetrievalOptions(top_k=5),
        plan,
        extra_query_provider=lambda: ["改写后的查询"],
    )

    # 主查询会被多通道复用（主检索 + episode 补召 + 日记补召），
    # 因此只断言「改写查询被调用了一次」而不是严格序列。
    assert calls.count("改写后的查询") == 1
    assert calls[0] == "你固定哪天出门采买", "主查询必须先检索"
    # 原查询无命中 → 只有改写查询的候选被补进来
    assert [r.memory_id for r in results] == ["m-habit"]


def test_retrieve_dedupes_same_memory_from_extra_query(monkeypatch):
    def _fake_deep(self, query, owner_key, options):
        return [_result("m-1", "同一条记忆", 0.5)]

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("我喜欢什么", OWNER)

    results = retriever.retrieve(
        "我喜欢什么",
        OWNER,
        RetrievalOptions(top_k=5),
        plan,
        extra_query_provider=lambda: ["我喜欢喝什么"],
    )

    assert [r.memory_id for r in results] == ["m-1"]


def test_retrieve_ignores_failing_extra_query(monkeypatch):
    def _fake_deep(self, query, owner_key, options):
        if query == "会炸的查询":
            raise RuntimeError("boom")
        return [_result("m-1", "正常记忆", 0.5)]

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("我喜欢什么", OWNER)

    results = retriever.retrieve(
        "我喜欢什么",
        OWNER,
        RetrievalOptions(top_k=5),
        plan,
        extra_query_provider=lambda: ["会炸的查询"],
    )

    assert [r.memory_id for r in results] == ["m-1"]


# =========================================================
# 2. 改写失败一律退回单查询
# =========================================================


class _FakeModel:
    def __init__(self, content, delay: float = 0.0):
        self._content = content
        self._delay = delay

    def invoke(self, prompt):  # noqa: ARG002
        import time

        if self._delay:
            time.sleep(self._delay)
        return type("Msg", (), {"content": self._content})()


def _patch_rewriter(monkeypatch, model, timeout: float = 0.2):
    from internal.config.memory_settings import settings

    monkeypatch.setattr(MemoryQueryRewriter, "_model", model, raising=False)
    monkeypatch.setattr(
        MemoryQueryRewriter,
        "_build_prompt",
        staticmethod(lambda query: f"rewrite:{query}"),
    )
    monkeypatch.setattr(
        settings.query_rewrite, "timeout_seconds", timeout, raising=False
    )
    monkeypatch.setattr(settings.query_rewrite, "enabled", True, raising=False)


def test_rewrite_timeout_returns_none(monkeypatch):
    _patch_rewriter(monkeypatch, _FakeModel("我固定哪天出门采买", delay=0.6), timeout=0.1)
    assert MemoryQueryRewriter().rewrite("你固定哪天出门采买") is None


def test_rewrite_empty_or_identical_returns_none(monkeypatch):
    _patch_rewriter(monkeypatch, _FakeModel(""))
    assert MemoryQueryRewriter().rewrite("你固定哪天出门采买") is None

    _patch_rewriter(monkeypatch, _FakeModel("你固定哪天出门采买"))
    assert MemoryQueryRewriter().rewrite("你固定哪天出门采买") is None


def test_rewrite_disabled_returns_none(monkeypatch):
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.query_rewrite, "enabled", False, raising=False)
    assert MemoryQueryRewriter().rewrite("你固定哪天出门采买") is None


def test_rewrite_normalizes_output(monkeypatch):
    _patch_rewriter(monkeypatch, _FakeModel('「我固定哪天出门采买？」\n多余的第二行'))
    assert MemoryQueryRewriter().rewrite("你固定哪天出门采买") == "我固定哪天出门采买"


# =========================================================
# 3. 对话入口：改写生效 + 无关候选仍被门槛挡住
# =========================================================


def test_retrieve_for_chat_uses_rewrite(monkeypatch):
    """原查询无命中时，改写查询的候选应被补进来并注入。"""
    seen: list[str] = []

    def _fake_deep(self, query, owner_key, options):
        seen.append(query)
        if query == "我固定哪天出门采买":
            return [_result("m-habit", "我每周六早上去镇上赶集", 0.5)]
        return []

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    monkeypatch.setattr(
        MemoryRetriever,
        "_rewrite_extra_queries",
        lambda self, query, **kwargs: ["我固定哪天出门采买"],
    )
    retriever = MemoryRetriever(neo4j_driver=None, db=None)

    text = retriever.retrieve_for_chat("你固定哪天出门采买", OWNER, max_chars=6000)

    assert "我固定哪天出门采买" in seen
    assert "赶集" in text


def test_strong_base_result_does_not_escalate(monkeypatch):
    """原查询已有高分命中时**不得**升级到改写查询（真实数据上并集会挤掉真目标）。"""
    calls: list[str] = []

    def _fake_deep(self, query, owner_key, options):
        calls.append(query)
        strong = _result("m-good", "我每周六早上去镇上赶集", 0.6)
        strong.metadata["rerank_score"] = 0.6
        return [strong]

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("我哪天去赶集", OWNER)

    results = retriever.retrieve(
        "我哪天去赶集",
        OWNER,
        RetrievalOptions(top_k=5),
        plan,
        extra_query_provider=lambda: ["我固定哪天出门采买"],
    )

    assert "我固定哪天出门采买" not in calls, "有强命中时不得升级到改写查询"
    assert calls and set(calls) == {"我哪天去赶集"}, "补召通道复用主查询，但不得用改写查询"
    assert [r.memory_id for r in results] == ["m-good"]


def test_extra_query_noise_is_filtered_by_rerank_floor(monkeypatch):
    """附加查询带回来的无关候选（rerank 概率 1e-5）不得注入。"""

    def _fake_deep(self, query, owner_key, options):
        noise = _result("m-noise", "用户最喜欢的颜色是蓝色", 0.9)
        noise.metadata["rerank_score"] = 0.00001
        if query == "改写后的查询":
            return [noise]
        return []

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("量子纠缠退相干", OWNER)

    results = retriever.retrieve(
        "量子纠缠退相干",
        OWNER,
        RetrievalOptions(top_k=5),
        plan,
        extra_query_provider=lambda: ["改写后的查询"],
    )

    assert results == []
