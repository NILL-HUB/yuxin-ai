"""模糊提问澄清（反问 + A/B 候选）的回归测试。

触发条件（2026-11-11 实测）：rerank top1 < 1% —— 正常召回 top1 在 2%–90%，
而模糊指代（「这样搭配着行吗」0.0011）只有千分位，此时「最相关那条」也是错的。
"""

from datetime import UTC, datetime

from internal.entity.memory_recall_entity import MemoryRecallOutcome
from internal.model.memory_models import RetrievalResult
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.retriever import MemoryRetriever

OWNER = "11111111-1111-1111-1111-111111111111"


def _result(content: str, rerank: float) -> RetrievalResult:
    return RetrievalResult(
        memory_id=content[:8],
        content=content,
        score=0.4,
        source="hybrid",
        timestamp=datetime.now(UTC),
        metadata={"rerank_score": rerank},
    )


def _plan(query: str):
    return MemoryRecallPolicy.build(query, OWNER)


def test_low_top1_triggers_clarify_with_two_options():
    r = MemoryRetriever(neo4j_driver=None, db=None)
    results = [
        _result("用户：支付宝密码忘了得去银行重置；助手：去银行重置", 0.0198),
        _result("用户：家里的猫抓沙发；助手：买个猫抓板", 0.0009),
        _result("用户：电动车后胎漏气；助手：周末去修", 0.0007),
    ]
    # 手动压低 top1，模拟模糊提问
    for item in results:
        item.metadata["rerank_score"] = item.metadata["rerank_score"] * 0.01
    out = r._detect_clarify("这样搭配着行吗", results, _plan("这样搭配着行吗"))

    assert out["reason"] == "ambiguous_query"
    assert [o["id"] for o in out["options"]] == ["A", "B"]
    # label 去掉「用户：/助手：」前后缀
    assert out["options"][0]["label"].startswith("支付宝密码忘了")


def test_high_top1_does_not_clarify():
    r = MemoryRetriever(neo4j_driver=None, db=None)
    results = [_result("用户：养的多肉被晒死了", 0.025), _result("用户：别的", 0.001)]
    assert r._detect_clarify("我养的花咋样了", results, _plan("我养的花咋样了")) == {}


def test_greeting_and_long_query_do_not_clarify():
    r = MemoryRetriever(neo4j_driver=None, db=None)
    low = [_result("用户：A 事件", 0.0001), _result("用户：B 事件", 0.0001)]
    assert r._detect_clarify("你好", low, _plan("你好")) == {}

    long_q = "我想问一下关于我之前说的那件关于饮食搭配还有橄榄油的事情到底行不行"
    assert r._detect_clarify(long_q, low, _plan(long_q)) == {}


def test_missing_rerank_scores_does_not_clarify():
    r = MemoryRetriever(neo4j_driver=None, db=None)
    results = [_result("用户：A", 0.0), _result("用户：B", 0.0)]
    assert r._detect_clarify("那个咋办", results, _plan("那个咋办")) == {}


def test_single_candidate_does_not_clarify():
    """只剩一个候选时无法做 A/B（第三个入口是自定义，不能替代两个选项）。"""
    r = MemoryRetriever(neo4j_driver=None, db=None)
    results = [_result("用户：唯一一条", 0.0001)]
    assert r._detect_clarify("那个咋办", results, _plan("那个咋办")) == {}


def test_outcome_clarify_payload_shape():
    outcome = MemoryRecallOutcome(
        text="",
        clarify={"reason": "ambiguous_query", "options": [{"id": "A", "label": "x"}]},
    )
    assert outcome.needs_clarify is True
    payload = outcome.clarify_payload()
    assert payload == {
        "reason": "ambiguous_query",
        "query": "",
        "options": [{"id": "A", "label": "x"}],
    }
    assert MemoryRecallOutcome().needs_clarify is False
