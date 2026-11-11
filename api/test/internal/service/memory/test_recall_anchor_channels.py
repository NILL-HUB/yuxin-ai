"""问法向量通道 / 检索表示 / ID 归一 / plan 换查询 的回归测试。

每个用例都对应一次**真实故障或真实缺陷**（2026-11-10 端到端调优中发现）：
1. `_question_vector_recall` 的 owner 谓词别名（曾经写成问法表别名 `q`，导致
   `column q.owner_type does not exist`，并让整个 PG 事务 aborted、所有检索级联失败）；
2. rerank 文档必须包含锚点（只喂 `content` 时口语候选被打成低分、在 top_k 截断时丢掉）；
3. 同一记忆的 PG uuid 与 Neo4j node_id 必须归一（否则一条记忆占两个候选名额）；
4. `MemoryRecallPolicy.with_query` 只重算查询侧判定，不得覆盖入口指定的 views/min_score。
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from internal.model.memory_models import RetrievalOptions, RetrievalResult
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.reranker import MemoryReranker
from internal.service.memory.retriever import MemoryRetriever

OWNER = str(uuid4())


def _result(memory_id: str, content: str, score: float = 0.5, metadata=None):
    return RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=score,
        source="hybrid",
        timestamp=datetime.now(UTC),
        metadata=metadata or {},
    )


# =========================================================
# 1. 问法向量通道：owner 谓词必须落在 user_memory（um）上
# =========================================================


class _CapturedSQL:
    def __init__(self):
        self.statements: list[str] = []

    def __call__(self, sql, params):
        self.statements.append(str(sql))
        return self

    def fetchall(self):
        return []


def _patch_dimension_1536(monkeypatch):
    from internal.service.embedding_table_router import EmbeddingTableRouter

    router = EmbeddingTableRouter.get_instance()
    monkeypatch.setattr(router, "resolve_system_default_dimension", lambda: 1536)


def test_question_vector_recall_pins_owner_scope_on_question_table(monkeypatch):
    """回归：owner 谓词打在**问法表**（别名 q）上。

    2026-11-10 的坑是反过来的——当时问法表还没有 owner 列，写 q 会报
    "column q.owner_type does not exist"；2026-11-11 迁移补上三主体归属列后，
    必须写 q 才能查到 admin/agent 主体的问法行（写 um 只会命中用户主体）。
    """
    _patch_dimension_1536(monkeypatch)
    captured = _CapturedSQL()

    class _Session:
        def execute(self, sql, params):
            return captured(sql, params)

        def rollback(self):
            pass

    class _DB:
        session = _Session()

    retriever = MemoryRetriever(neo4j_driver=None, db=_DB())
    retriever._question_vector_recall([0.1] * 1536, OWNER, 5, None, "hot_warm")

    assert captured.statements, "应当发出查询"
    sql = captured.statements[0]
    assert "q.owner_type" in sql
    assert "q.owner_account_id" in sql
    assert "um.owner_type" not in sql
    assert "user_memory_question_embedding_1536 q" in sql


def test_question_vector_recall_returns_empty_on_query_error(monkeypatch):
    """查询失败必须静默返回空并回滚，绝不能让事务污染后续检索分支。"""
    _patch_dimension_1536(monkeypatch)

    class _Session:
        def __init__(self):
            self.rolled_back = False

        def execute(self, sql, params):
            raise RuntimeError("boom")

        def rollback(self):
            self.rolled_back = True

    session = _Session()

    class _DB:
        pass

    _DB.session = session
    retriever = MemoryRetriever(neo4j_driver=None, db=_DB())
    assert retriever._question_vector_recall([0.1] * 1536, OWNER, 5, None, "hot_warm") == []
    assert session.rolled_back is True


# =========================================================
# 2. rerank 文档 = 检索表示（摘要 + 锚点）
# =========================================================


def test_rerank_document_text_includes_anchors():
    item = _result(
        "m1",
        "在盒马买西兰花、胡萝卜、鸡胸肉",
        metadata={
            "questions": ["这周菜还够吃吗", "平时在哪儿买菜"],
            "aliases": ["买菜", "食材"],
            "memory_point": "盒马那盒西兰花",
        },
    )
    doc = MemoryReranker._document_text(item)
    assert "在盒马买西兰花" in doc
    assert "这周菜还够吃吗" in doc
    assert "买菜" in doc
    assert "盒马那盒西兰花" in doc


def test_rerank_document_text_without_anchors_is_content_only():
    item = _result("m1", "用户喜欢蓝色", metadata={})
    assert MemoryReranker._document_text(item) == "用户喜欢蓝色"


def test_rerank_document_text_truncates():
    item = _result(
        "m1",
        "内容" * 800,
        metadata={"questions": ["问题" * 40] * 10},
    )
    assert len(MemoryReranker._document_text(item)) <= 1000


# =========================================================
# 3. 候选 ID 空间归一（PG uuid ↔ Neo4j node_id）
# =========================================================

UUID_A = "021c22cb-d255-49b6-8dda-7bee855277dc"
NODE_A = "6593a560-02f4-4d8b-be4e-d597fbd8ea06"
UUID_B = "1b08efa8-894d-46b4-9d07-976a9abe40ae"
NODE_B = "31ab542b-8150-40df-85cf-7105f5aa40da"


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Row:
    def __init__(self, mid, nid):
        self.mid = mid
        self.nid = nid


class _OwnerSession:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params):
        return _Rows(self._rows)

    def rollback(self):
        pass


class _OwnerDB:
    def __init__(self, rows):
        self.session = _OwnerSession(rows)


def test_canonicalize_merges_uuid_and_node_id_forms():
    """同一条记忆以 uuid 与 node_id 各出现一次 → 合并为一条，ID 归一到 node_id。"""
    db = _OwnerDB([_Row(UUID_A, NODE_A), _Row(UUID_B, NODE_B)])
    retriever = MemoryRetriever(neo4j_driver=None, db=db)
    candidates = {
        UUID_A: _result(UUID_A, "用户在学SQL；想自己查订单漏斗", 0.44, {"memory_type": "episode"}),
        NODE_B: _result(NODE_B, "用户最近在控制精制糖", 0.46, {"memory_type": "habit"}),
        # 同一记忆的第二个身份（问法通道走 PG uuid）
        UUID_B: _result(UUID_B, "用户最近在控制精制糖", 0.87, {"memory_type": "habit"}),
    }
    merged = retriever._canonicalize_candidate_ids(candidates, OWNER)

    assert set(merged) == {NODE_A, NODE_B}
    assert merged[NODE_A].content.startswith("用户在学SQL")
    # 去重后保留先到的那条（不重算分数/来源），只补 metadata 与空字段
    assert merged[NODE_B].content == "用户最近在控制精制糖"
    assert merged[NODE_B].metadata.get("memory_type") == "habit"
    assert len(merged) == 2


def test_canonicalize_noop_when_db_unavailable():
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    candidates = {UUID_A: _result(UUID_A, "x", 0.4, {})}
    assert retriever._canonicalize_candidate_ids(candidates, OWNER) is candidates


# =========================================================
# 4. plan 换查询：只重算查询侧判定
# =========================================================


def test_with_query_recomputes_topic_terms_only():
    plan = MemoryRecallPolicy.build("那它多少钱？", OWNER)
    new_plan = MemoryRecallPolicy.with_query(plan, "在盒马买菜花多少钱")

    assert new_plan.query == "在盒马买菜花多少钱"
    # 查询侧判定被重算
    assert new_plan.topic_terms != plan.topic_terms
    # 入口指定的语义保持不变
    assert new_plan.views == plan.views
    assert new_plan.min_score == plan.min_score
    assert new_plan.profile_only == plan.profile_only
    assert new_plan.include_goals == plan.include_goals


def test_with_query_empty_text_keeps_plan():
    plan = MemoryRecallPolicy.build("那它多少钱？", OWNER)
    assert MemoryRecallPolicy.with_query(plan, "   ") is plan


# =========================================================
# 5. 追问：检索与重排都改用消解句
# =========================================================


def test_retrieve_uses_effective_query_for_search(monkeypatch):
    """追问时深检的主查询必须是消解后的句子，而不是原句。"""
    seen: list[str] = []

    def _fake_deep(self, query, owner_key, options):
        seen.append(query)
        return [_result("m-fish", "用户每周吃两次深海鱼", 0.5)]

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    monkeypatch.setattr(MemoryRetriever, "_append_episode_recall",
                        lambda self, q, o, so, p, r: r)
    monkeypatch.setattr(MemoryRetriever, "_touch_access_best_effort",
                        lambda self, r, o: None)

    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("那它健康吗？", OWNER)
    retriever.retrieve(
        "那它健康吗？",
        OWNER,
        RetrievalOptions(top_k=5),
        plan=plan,
        extra_queries=["每周吃两次深海鱼健康吗"],
    )

    assert seen and seen[0] == "每周吃两次深海鱼健康吗"
