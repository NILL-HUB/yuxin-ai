"""检索通道融合、重排公平性、组装标注与查询缓存回归测试（2026-12-19）。

对应 1000 条合成基准上定位出的四类真实缺陷：
1. 多通道去重时丢弃后到通道证据（语义先入池后，词面 top1 被跳过）→ 融合每通道最大分；
2. rerank 按 source 顺序填满名额，episode/diary 补召永远落在未打分 tail 后被门槛清零 →
   按召回分组轮转配额；
3. PolicyRouter ASCII 关键词子串匹配把英文里的 "hi"（Thinking）误判成 GREETING；
4. 注入文本未做信息更新标注、查询向量在补召中重复请求 embedding API。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from internal.model.memory_models import RetrievalResult, RetrievalScore
from internal.service.memory.policy_router import ConversationIntent, PolicyRouter
from internal.service.memory.reranker import MemoryReranker
from internal.service.memory.retriever import (
    MemoryRetriever,
    _accumulate_channel_candidate,
    _channel_scores_from_result,
)

OWNER = "00000000-0000-0000-0000-000000000001"


def _result(memory_id, content, score, source, *, breakdown=None, metadata=None):
    item = RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=score,
        source=source,
        metadata=dict(metadata or {}),
    )
    item.score_breakdown = breakdown or RetrievalScore(total=score)
    return item


def test_accumulated_semantic_and_lexical_evidence_raises_hybrid_score():
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    pool: dict[str, RetrievalResult] = {}
    semantic = _result(
        "m1", "在青禾小馆29号店我最喜欢点白桃乌龙", 0.5, "semantic",
    )
    semantic.score_breakdown = RetrievalScore(semantic=0.5, total=0.5)
    lexical = _result(
        "m1", "在青禾小馆29号店我最喜欢点白桃乌龙", 1.0, "lexical",
        metadata={"timestamp_estimated": True},
    )
    lexical.score_breakdown = RetrievalScore(keyword=1.0, total=1.0)

    _accumulate_channel_candidate(pool, lexical)
    _accumulate_channel_candidate(pool, semantic)

    merged = pool["m1"]
    scores = _channel_scores_from_result(merged)
    assert scores["semantic"] == pytest.approx(0.5)
    assert scores["keyword"] == pytest.approx(1.0)
    assert merged.source == "hybrid"
    assert "semantic" in merged.metadata["retrieval_sources"]
    assert "lexical" in merged.metadata["retrieval_sources"]
    # 融合分必须高于只看 semantic 的分支（0.5）
    hybrid = retriever._hybrid_score(merged, None, "青禾小馆29号店")
    semantic_only = retriever._hybrid_score(semantic, None, "青禾小馆29号店")
    assert hybrid > semantic_only


def test_lexical_first_then_semantic_keeps_real_timestamp_and_content():
    pool: dict[str, RetrievalResult] = {}
    lexical = _result(
        "m2", "短", 0.9, "lexical", metadata={"timestamp_estimated": True},
    )
    lexical.score_breakdown = RetrievalScore(keyword=0.9, total=0.9)
    semantic = _result(
        "m2", "完整内容更长", 0.4, "semantic", metadata={"memory_type": "preference"},
    )
    semantic.score_breakdown = RetrievalScore(semantic=0.4, total=0.4)
    semantic.timestamp = semantic.timestamp.replace(year=2020)
    _accumulate_channel_candidate(pool, lexical)
    _accumulate_channel_candidate(pool, semantic)
    merged = pool["m2"]
    assert merged.timestamp.year == 2020, "词面估算的当前时间不得覆盖真实记录时间"
    assert "timestamp_estimated" not in merged.metadata
    assert merged.content == "完整内容更长"
    assert merged.metadata["memory_type"] == "preference"


def test_canonicalize_merges_channel_scores_from_uuid_and_node_forms():
    uuid_a = "11111111-1111-1111-1111-111111111111"
    node_a = "22222222-2222-2222-2222-222222222222"

    class _Row:
        def __init__(self):
            self.mid = uuid_a
            self.nid = node_a

    class _Rows:
        def fetchall(self):
            return [_Row()]

    class _Session:
        def execute(self, sql, params):
            return _Rows()

        def rollback(self):
            pass

    db = SimpleNamespace(session=_Session())
    retriever = MemoryRetriever(neo4j_driver=None, db=db)
    candidate_uuid = _result(
        uuid_a, "内容", 1.0, "lexical", metadata={"timestamp_estimated": True},
    )
    candidate_uuid.score_breakdown = RetrievalScore(keyword=1.0, total=1.0)
    candidate_node = _result(node_a, "内容", 0.55, "semantic")
    candidate_node.score_breakdown = RetrievalScore(semantic=0.55, total=0.55)

    merged = retriever._canonicalize_candidate_ids(
        {uuid_a: candidate_uuid, node_a: candidate_node}, OWNER
    )
    assert list(merged) == [node_a]
    item = merged[node_a]
    scores = _channel_scores_from_result(item)
    assert scores["semantic"] == pytest.approx(0.55)
    assert scores["keyword"] == pytest.approx(1.0)
    assert item.memory_id == node_a


def test_reranker_select_candidates_fair_across_segments():
    results = []
    for i in range(300):
        results.append(
            _result(f"main-{i}", f"主检索{i}", 1.0 - i * 0.001, "hybrid",
                    metadata={"channel_scores": {"semantic": 0.5}})
        )
    for i in range(300):
        results.append(
            _result(
                f"ep-{i}", f"补召{i}", 1.0 - i * 0.001, "semantic",
                metadata={"recall_segment": "episode_supplement"},
            )
        )
    for i in range(10):
        results.append(
            _result(
                f"diary-{i}", f"日记{i}", 0.5, "semantic",
                metadata={"recall_segment": "diary_supplement"},
            )
        )

    picked = MemoryReranker._select_candidates(results, 300)
    ids = {x.memory_id for x in picked}
    assert len(picked) == 300
    # 关键：episode 补召不能整体饿死——原实现下 300 名额全被主检索占满
    assert "ep-0" in ids and "ep-133" in ids
    assert "main-0" in ids and "diary-0" in ids
    assert sum(1 for x in picked if x.memory_id.startswith("ep-")) >= 100


def test_policy_router_ascii_word_boundary_avoids_greeting_false_positive():
    router = PolicyRouter()
    thinking = router.classify_query("How many pages into \"Thinking Fast and Slow\" am I?")
    assert thinking.intent == ConversationIntent.FACTUAL
    assert router.classify_query("hi").intent == ConversationIntent.GREETING
    assert router.classify_query("hello!").intent == ConversationIntent.GREETING


def test_assemble_text_annotates_update_statement_and_reads_per_item_config(monkeypatch):
    item = _result(
        "m3",
        "我原来用随手记，现在改成用支付宝账本记账，旧账号不用了。",
        0.9,
        "semantic",
        metadata={"timestamp_estimated": True},
    )
    out = MemoryRetriever._assemble_text([item], max_chars=1000)
    assert "（当前）" in out and "支付宝账本" in out
    assert "（原为）" in out and "随手记（已作废）" in out

    monkeypatch.setattr(
        "internal.config.memory_settings.settings.retrieval.assemble_per_item",
        12,
    )
    clipped = MemoryRetriever._assemble_text([item], max_chars=1000)
    assert len(clipped) <= 12


def test_query_embedding_cached_per_retriever_instance():
    calls = []

    class _Embeddings:
        model = "BAAI/bge-m3"

        def embed_query(self, text):
            calls.append(text)
            return [0.1, 0.2]

    fake = SimpleNamespace(embeddings=_Embeddings())
    retriever = MemoryRetriever(neo4j_driver=None, db=None, embeddings_service=fake)
    assert retriever._embed_query("查询A") == [0.1, 0.2]
    assert retriever._embed_query("查询A") == [0.1, 0.2]
    assert len(calls) == 1
    assert retriever._embed_query("查询B") == [0.1, 0.2]
    assert len(calls) == 2


def test_recall_gate_rules_route_personal_facts_to_full():
    from internal.service.memory.recall_gate import NEED_FULL, rule_need

    for query in (
        "我的车牌号是多少？",
        "我在济南安康72号诊所查出对什么过敏？",
        "What is my license plate number?",
        "How many pages into Deep Work am I?",
        "Where am I going for my business trip next month?",
    ):
        out = rule_need(query)
        assert out is not None and out.need == NEED_FULL, query
    # 通用任务仍交 LLM / 保持非 full 规则
    assert rule_need("帮我写一个快速排序") is None
    assert rule_need("你好") is not None and rule_need("你好").need == "none"


def test_recall_plan_marks_enumeration_queries_without_external_leak():
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    plan = MemoryRecallPolicy.build("装修时我有哪些偏好和要求？")
    assert plan.enumeration_recall is True
    assert plan.profile_only is False
    assert MemoryRecallPolicy.build("我的车牌号是多少？").enumeration_recall is False
    # 外部资讯（新闻）不得因「有哪些」被拿去做全量枚举扩张
    external = MemoryRecallPolicy.build("今天有哪些新闻？")
    assert external.profile_only is True and external.enumeration_recall is False
    updated = MemoryRecallPolicy.with_query(plan, "列出我的全部存钱目标")
    assert updated.enumeration_recall is True


def test_lexical_rare_tokens_prefers_unique_entity_and_filters_template_words(monkeypatch):
    from internal.service.memory.lexical_recall import LexicalRecallService

    svc = LexicalRecallService()
    monkeypatch.setattr(
        svc,
        "_load_index",
        lambda _owner: {"idf": {"卢辰": 6.9, "重点": 2.4, "会员": 2.8, "项目": 1.2}},
    )
    rare = svc.rare_tokens(
        "项目负责人是卢辰，今年重点交付会员增长",
        OWNER,
        exclude_text="项目的负责人是谁",
        top_k=2,
    )
    assert rare == ["卢辰"], rare


def test_crosslingual_detection_and_eager_translation(monkeypatch):
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    assert retriever._is_crosslingual_query("What is my license plate number?") is True
    assert retriever._is_crosslingual_query("《Deep Work》我读到第几页了？") is False

    class _FakeRewriter:
        def translate_to_chinese(self, query, **kwargs):  # noqa: ARG002
            return "我的车牌号是多少"

        def resolve(self, query, history, **kwargs):  # noqa: ARG002
            return "那辆车的车牌号是多少"

    retriever._query_rewriter = _FakeRewriter()
    assert retriever._crosslingual_queries("What is my license plate?") == ["我的车牌号是多少"]
    assert retriever._eager_queries("What is my license plate?", []) == ["我的车牌号是多少"]
    assert retriever._eager_queries("那它的车牌号是多少？", ["我名下那辆车"]) == ["那辆车的车牌号是多少"]


def test_bridge_marks_existing_candidate_for_rerank(monkeypatch):
    from internal.service.memory.lexical_recall import LexicalRecallService
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    seed = _result("m-a", "项目「X1」的负责人是卢辰", 0.8, "semantic")
    existing_b = _result("m-b", "卢辰平时在A区办公，分机号是8000", 0.5, "semantic")
    existing_b.score_breakdown = RetrievalScore(semantic=0.5, total=0.5)

    class _FakeLex:
        def rare_tokens(self, *args, **kwargs):
            return ["卢辰"]

        def search(self, *args, **kwargs):
            return [("m-b", 1.0, existing_b.content)]

    monkeypatch.setattr(
        "internal.service.memory.lexical_recall.LexicalRecallService",
        lambda: _FakeLex(),
    )
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("项目X1的负责人平时坐在哪里？")
    out = retriever._append_bridge_recall(
        "项目X1的负责人平时坐在哪里？", OWNER, None, plan, [seed, existing_b]
    )
    merged = next(x for x in out if x.memory_id == "m-b")
    assert merged.metadata.get("bridge_hit") is True
    assert _channel_scores_from_result(merged).get("keyword", 0) == 1.0
