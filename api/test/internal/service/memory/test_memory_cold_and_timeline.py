"""冷层深召回 + 日记分层/时间线（2026-11-05）。

关键契约：
1. 常规召回只查 hot/warm；显式回忆（很久以前/曾经/还记得）允许第二段 cold；
2. cold 结果标注 `is_old_memory`，且不吃 min_score（时间衰减必然低分）；
3. 日记摘要必须落 `digest_kind`，时间线按 `day` 查询而不是 BM25。
"""
from datetime import UTC, datetime
from uuid import uuid4

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.model.memory_models import (
    EventSource,
    MemoryEvent,
    RetrievalOptions,
    RetrievalResult,
)
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.retriever import MemoryRetriever


def _result(memory_id, content, score, *, old=False):
    result = RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=score,
        source="semantic",
        timestamp=datetime.now(UTC),
        metadata={"memory_type": "episode"},
    )
    if old:
        result.metadata = {**result.metadata, "is_old_memory": True}
    return result


def test_plan_allows_cold_for_explicit_far_memory():
    plan = MemoryRecallPolicy.build("你还记得很久以前我说过的那件事吗", str(uuid4()))
    assert plan.allow_cold is True
    assert plan.cold_priority is True

    plan = MemoryRecallPolicy.build("你记得我喜欢什么吗", str(uuid4()))
    assert plan.allow_cold is True
    assert plan.cold_priority is False

    plan = MemoryRecallPolicy.build("帮我写一个快速排序", str(uuid4()))
    assert plan.allow_cold is False


def test_tier_clause_modes():
    hot = MemoryRetriever._recallable_clause("n")
    cold = MemoryRetriever._recallable_clause("n", "cold")
    all_tiers = MemoryRetriever._recallable_clause("n", "all")

    assert "'hot', 'warm'" in hot
    assert "n.storage_tier = 'cold'" in cold
    assert "storage_tier" not in all_tiers


def test_vector_recall_cold_only_sql(monkeypatch):
    from internal.service.embedding_table_router import EmbeddingTableRouter

    class _CapturedSQL:
        def __init__(self):
            self.statements = []

        def execute(self, sql, params=None):
            self.statements.append((str(sql), params or {}))
            return self

        def all(self):
            return []

    class _FakeDB:
        def __init__(self):
            self.session = _CapturedSQL()

    class _StubRouter:
        def resolve_system_default_dimension(self):
            return 1536

        def ensure_tables_for_dimension(self, dimension):
            return True

        def get_user_memory_table_name(self, dimension):
            return f"user_memory_embedding_{dimension}"

    monkeypatch.setattr(
        EmbeddingTableRouter,
        "get_instance",
        staticmethod(lambda db=None: _StubRouter()),
    )
    db = _FakeDB()
    retriever = MemoryRetriever(db=db)
    retriever._vector_recall(
        query_embedding=[0.1] * 8,
        owner_key=MemoryOwnerKey.for_user(uuid4()).to_key(),
        top_k=3,
        tier_mode="cold",
    )
    sql_text = " ".join(s for s, _ in db.session.statements)
    assert "um.metadata->>'storage_tier' = 'cold'" in sql_text
    assert "'hot', 'warm'" not in sql_text


def test_retrieve_appends_cold_when_priority(monkeypatch):
    retriever = MemoryRetriever(db=None)
    calls = []

    hot = _result("hot-1", "近期记忆", 0.9)
    cold = _result("cold-1", "很久以前的记忆", 0.01)

    def _fake_deep(query, owner_key, options):
        # 记录 (层级, 视图)：非 episodes 视图会额外补召一段 episodes（2026-11-07）
        calls.append((options.tier_mode, tuple(options.view_names or ())))
        if options.tier_mode == "cold":
            return [cold]
        return [hot]

    monkeypatch.setattr(retriever, "_system2_deep_search", _fake_deep)
    owner = str(uuid4())
    plan = MemoryRecallPolicy.build("你还记得很久以前我说过的那件事吗", owner)

    results = retriever.retrieve(
        "你还记得很久以前我说过的那件事吗",
        owner,
        options=RetrievalOptions(prefer_deep=True, top_k=2),
        plan=plan,
    )

    # ① 主深检 ② episodes 补充召回（plan 视图不含 episodes 时总会补）
    # ③ 近期日记补充召回（2026-11-10：diary 也挂锚点，窗口内参与召回）④ 冷层
    assert [c[0] for c in calls] == ["hot_warm", "hot_warm", "hot_warm", "cold"]
    assert calls[1][1] == ("episodes",)
    assert calls[2][1] == ("diary",)
    assert [r.memory_id for r in results] == ["cold-1", "hot-1"]
    assert results[0].metadata.get("is_old_memory") is True
    assert "（较早记忆）" in MemoryRetriever._assemble_text(results, 500)


def test_retrieve_skips_cold_when_not_needed(monkeypatch):
    retriever = MemoryRetriever(db=None)
    calls = []

    def _fake_deep(query, owner_key, options):
        # 记录 (层级, 视图)：非 episodes 视图会额外补召一段 episodes（2026-11-07）
        calls.append((options.tier_mode, tuple(options.view_names or ())))
        return [
            _result("hot-1", "第一条", 0.9),
            _result("hot-2", "第二条", 0.9),
        ]

    monkeypatch.setattr(retriever, "_system2_deep_search", _fake_deep)
    # 关掉真实重排：本用例只验证冷层触发条件，不依赖外部模型服务
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    owner = str(uuid4())
    plan = MemoryRecallPolicy.build("你记得我喜欢什么吗", owner)

    retriever.retrieve(
        "你记得我喜欢什么吗",
        owner,
        options=RetrievalOptions(prefer_deep=True, top_k=2),
        plan=plan,
    )

    # 只跑主深检：视图已含 episodes（不补召），结果数 ≥ cold_min（不查冷层）
    assert [c[0] for c in calls] == ["hot_warm"]


def test_diary_timeline_query_and_assemble():
    from internal.service.memory.diary_timeline import DiaryTimeline

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def data(self):
            return self._rows

    class _Session:
        def __init__(self):
            self.calls = []

        def run(self, cypher, **params):
            self.calls.append((cypher, params))
            if "MATCH (n:Episode)" in cypher:
                return _Result([])
            return _Result(
                [
                    {"node_id": "d1", "day": "2026-11-04", "digest_kind": "raw",
                     "period_start": "2026-11-04", "period_end": "2026-11-04",
                     "content": "用户：写了周报"},
                    {"node_id": "d2", "day": "2026-11-04", "digest_kind": "daily",
                     "period_start": "2026-11-04", "period_end": "2026-11-04",
                     "content": "- 写周报"},
                    {"node_id": "d3", "day": "2026-11-01", "digest_kind": "weekly",
                     "period_start": "2026-10-27", "period_end": "2026-11-02",
                     "content": "- 推进项目 A"},
                ]
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Driver:
        def __init__(self):
            self.session_obj = _Session()

        def session(self):
            return self.session_obj

    driver = _Driver()
    tl = DiaryTimeline(driver)
    entries = tl.query(
        MemoryOwnerKey.for_user(uuid4()).to_key(), start_day="2026-11-01", end_day="2026-11-04"
    )

    cypher, params = driver.session_obj.calls[0]
    assert "d.period_end >= $start_day" in cypher
    assert "coalesce(d.digest_kind, 'raw') IN $kinds" in cypher
    assert params["start_day"] == "2026-11-01"
    # 同一天 raw 优先于 daily
    assert [e["node_id"] for e in entries[:2]] == ["d1", "d2"]

    text = DiaryTimeline.assemble(entries)
    # 历史日期优先摘要（raw 含系统提示词/失败重试，注入噪声大）
    assert "2026-11-04 日摘要：- 写周报" in text
    assert "2026-10-27~2026-11-02 周摘要" in text


def test_write_diary_path_persists_digest_kind():
    from internal.service.memory.ledger_writer import LedgerWriter

    class _Session:
        def __init__(self):
            self.added = []
            self.committed = False

        def add(self, row):
            self.added.append(row)

        def flush(self):
            return None

        def commit(self):
            self.committed = True

        def rollback(self):
            return None

    class _DB:
        def __init__(self):
            self.session = _Session()

    account_id = uuid4()
    db = _DB()
    writer = LedgerWriter(db=db)
    writer._get_driver = lambda: None  # 无 Neo4j：仅验证 PG 投影
    event = MemoryEvent(
        content="x",
        source=EventSource.SYSTEM_OBSERVATION,
        user_id=str(account_id),
    )

    result = writer.write_diary_path(
        event=event,
        content="- 完成周报",
        digest_kind="daily",
        period_start="2026-11-04",
        period_end="2026-11-04",
        source_ids=["raw-1"],
    )

    assert result["digest_kind"] == "daily"
    row = db.session.added[0]
    assert row.metadata_["digest_kind"] == "daily"
    assert row.metadata_["period_start"] == "2026-11-04"
    assert row.metadata_["source_ids"] == ["raw-1"]
    assert db.session.committed is True
