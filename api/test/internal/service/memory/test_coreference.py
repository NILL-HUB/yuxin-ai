"""多轮指代消解的回归测试。

守住四条语义：
1. **无历史 → 原句直通**（不调用模型，零额外延迟）；
2. **消解失败/超时 → 原句直通**（fail-open，绝不让追问变成空召回）；
3. **消解无产出 → 确定性兜底**（「上一轮用户提问 + 本轮追问」拼接，只带回复述已有词）；
4. **消解成功 → 用补全后的问题检索**（历史里的实体能被带回查询）。
"""

from datetime import UTC, datetime
from uuid import uuid4

from internal.model.memory_models import RetrievalOptions, RetrievalResult
from internal.service.memory.query_rewriter import MemoryQueryRewriter
from internal.service.memory.retriever import MemoryRetriever

OWNER = str(uuid4())


def _result(memory_id: str, content: str) -> RetrievalResult:
    return RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=0.5,
        source="hybrid",
        timestamp=datetime.now(UTC),
        metadata={},
    )


class _FakeModel:
    def __init__(self, content, delay: float = 0.0):
        self._content = content
        self._delay = delay

    def invoke(self, prompt):  # noqa: ARG002
        import time

        if self._delay:
            time.sleep(self._delay)
        return type("Msg", (), {"content": self._content})()


def _patch(monkeypatch, model, timeout: float = 0.3):
    from internal.config.memory_settings import settings

    monkeypatch.setattr(MemoryQueryRewriter, "_model", model, raising=False)
    monkeypatch.setattr(
        MemoryQueryRewriter,
        "_build_prompt",
        staticmethod(lambda query: "rewrite:" + query),
    )
    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(lambda key, **kw: "coref:" + kw.get("history", "") + "|" + kw.get("query", "")),
    )
    monkeypatch.setattr(settings.query_rewrite, "timeout_seconds", timeout, raising=False)
    monkeypatch.setattr(settings.query_rewrite, "enabled", True, raising=False)


def test_resolve_without_history_returns_none(monkeypatch):
    _patch(monkeypatch, _FakeModel("我常喝的美式咖啡多少钱"))
    assert MemoryQueryRewriter().resolve("那它贵不贵", []) is None


def test_resolve_with_history_returns_self_contained_query(monkeypatch):
    _patch(monkeypatch, _FakeModel("我常喝的美式咖啡贵不贵"))
    out = MemoryQueryRewriter().resolve("那它贵不贵", ["我平时喝什么咖啡"])
    assert out == "我常喝的美式咖啡贵不贵"


def test_resolve_rejects_output_missing_quoted_history_anchor(monkeypatch):
    """历史引号实体被省略时拒绝消解结果，交给确定性兜底（2026-12-19 实测 5/100）。"""
    _patch(monkeypatch, _FakeModel("我下个月出差是去哪里"))
    out = MemoryQueryRewriter().resolve(
        "那趟出差是去哪里？",
        ["用户：我下个月出差，项目叫「Project B80」，航班订好了。"],
    )
    assert out is None


def test_resolve_accepts_output_preserving_quoted_history_anchor(monkeypatch):
    _patch(monkeypatch, _FakeModel("我下个月去 Project B80 出差是去哪里"))
    out = MemoryQueryRewriter().resolve(
        "那趟出差是去哪里？",
        ["用户：我下个月出差，项目叫「Project B80」，航班订好了。"],
    )
    assert out == "我下个月去 Project B80 出差是去哪里"


def test_resolve_timeout_returns_none(monkeypatch):
    _patch(monkeypatch, _FakeModel("我常喝的美式咖啡贵不贵", delay=0.6), timeout=0.1)
    assert MemoryQueryRewriter().resolve("那它贵不贵", ["我平时喝什么咖啡"]) is None


def test_resolve_disabled_returns_none(monkeypatch):
    from internal.config.memory_settings import settings

    _patch(monkeypatch, _FakeModel("x"))
    monkeypatch.setattr(settings.query_rewrite, "enabled", False, raising=False)
    assert MemoryQueryRewriter().resolve("那它贵不贵", ["我平时喝什么咖啡"]) is None


def test_coref_queries_deterministic_fallback_when_resolve_returns_none(monkeypatch):
    """消解无产出时用「上一轮用户提问 + 本轮追问」兜底（不生成新事实）。

    追问本身无内容词（「那条线住哪方便？」），原句检索必然空手；拼接至少把上一轮
    已有的实体带回来，且只是并集召回、不替换主查询。
    """
    _patch(monkeypatch, _FakeModel("那条线住哪方便"))  # 与原句相同 → 视为无效
    retriever = MemoryRetriever(neo4j_driver=None, db=None)

    out = retriever._coref_queries(
        "那条线住哪方便？", ["用户：周边自驾去哪好？", "助手：莫干山周末预算2000"]
    )

    assert out == ["周边自驾去哪好？ 那条线住哪方便？"]


def test_coref_queries_prefers_resolved_over_fallback(monkeypatch):
    _patch(monkeypatch, _FakeModel("莫干山那条线住哪方便"))
    retriever = MemoryRetriever(neo4j_driver=None, db=None)

    out = retriever._coref_queries(
        "那条线住哪方便？", ["用户：周边自驾去哪好？", "助手：莫干山周末预算2000"]
    )

    assert out == ["莫干山那条线住哪方便"]


def test_coref_queries_anchor_loss_falls_back_to_deterministic_query(monkeypatch):
    """消解丢失历史引号锚点时不采用残缺结果，退回上一轮提问+本轮追问。"""
    _patch(monkeypatch, _FakeModel("我下个月出差是去哪里"))
    retriever = MemoryRetriever(neo4j_driver=None, db=None)

    out = retriever._coref_queries(
        "那趟出差是去哪里？",
        ["用户：我下个月出差，项目叫「Project B80」，航班订好了。"],
    )

    assert out == ["我下个月出差，项目叫「Project B80」，航班订好了。 那趟出差是去哪里？"]


def test_coref_queries_no_history_returns_none(monkeypatch):
    _patch(monkeypatch, _FakeModel("x"))
    assert MemoryRetriever(neo4j_driver=None, db=None)._coref_queries("那它贵不贵", None) is None


def test_retrieve_for_chat_uses_resolved_query(monkeypatch):
    """消解后的查询进入检索：历史里的实体能把目标记忆带回来。"""
    seen: list[str] = []

    def _fake_deep(self, query, owner_key, options):
        seen.append(query)
        if "咖啡" in query:
            return [_result("m-coffee", "我常喝的美式咖啡一杯 22 元")]
        return []

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)

    text = retriever.retrieve_for_chat("我常喝的美式咖啡贵不贵", OWNER, max_chars=2000)

    assert "咖啡" in " ".join(seen)
    assert "22 元" in text
