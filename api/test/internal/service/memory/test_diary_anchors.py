"""diary 写入锚点 + 近期日记补召的回归测试。

对应 2026-11-10 的真实缺陷：日常轮次大多写进 diary，而锚点只挂在 FULL/SUMMARY
路径上 → 用户当天说的事换个说法追问就召不回（实测三条口语 probe 全 miss）。
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from internal.model.memory_models import RetrievalOptions, RetrievalResult
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.retriever import MemoryRetriever

OWNER = str(uuid4())


def _result(memory_id: str, content: str, ts: datetime | None = None):
    return RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=0.5,
        source="hybrid",
        timestamp=ts or datetime.now(UTC),
        metadata={"memory_type": "diary"},
    )


# =========================================================
# 1. diary 写入：向量 + 锚点都挂上
# =========================================================


def test_write_diary_path_forwards_embedding_and_upserts_projection(monkeypatch):
    from internal.service.memory.ledger_writer import LedgerWriter

    calls = {}

    def _fake_impl(self, event, content, owner_key=None, **kw):
        calls["content"] = content
        return {"memory_id": "node-1", "projection_id": "proj-1", "day": "2026-11-10"}

    def _fake_upsert(self, **kw):
        calls["upsert"] = kw
        return kw.get("point_id")

    monkeypatch.setattr(LedgerWriter, "_write_diary_path_impl", _fake_impl)
    monkeypatch.setattr(LedgerWriter, "upsert_memory_projection", _fake_upsert)
    writer = LedgerWriter.__new__(LedgerWriter)  # 不跑真实 __init__（需要 db/driver）
    from internal.model.memory_models import EventSource, MemoryEvent

    event = MemoryEvent(
        user_id=str(uuid4()),
        session_id="s1",
        content="用户：x；助手：y",
        source=EventSource.USER_MESSAGE,
    )
    out = writer.write_diary_path(
        event=event, content="用户：x；助手：y", embedding=[0.1] * 4
    )

    # impl 只负责落库；向量投影由公开方法编排（有 embedding 就写）
    upsert = calls["upsert"]
    assert upsert["vector"] == [0.1] * 4
    assert upsert["memory_type"] == "diary"
    assert upsert["point_id"] == "node-1"
    assert out["projection_id"] == "proj-1"


def test_write_diary_attaches_anchors_with_summary(monkeypatch):
    """日记写完要挂锚点，且锚点输入是 summary（已 strip 系统失败段落）。"""
    from internal.service.memory.memory_write_service import MemoryWriteService

    seen = {}

    class _Ledger:
        def write_diary_path(self, **kw):
            seen["embedding"] = kw.get("embedding")
            return {"memory_id": "node-1", "projection_id": "proj-1"}

    svc = MemoryWriteService.__new__(MemoryWriteService)
    svc.ledger_writer = _Ledger()
    svc._embed_text = lambda text: [0.2] * 4  # type: ignore[assignment]
    svc._attach_anchors = (  # type: ignore[assignment]
        lambda result, event, owner_key, text="": seen.update(
            {"anchor_text": text, "projection": result.get("projection_id")}
        )
    )

    from internal.model.memory_models import EventSource, MemoryEvent

    event = MemoryEvent(
        user_id=str(uuid4()),
        session_id="s1",
        content="用户：我想学陶艺；助手：好的",
        source=EventSource.USER_MESSAGE,
        metadata={"query": "我想学陶艺", "answer": "好的"},
    )
    svc._write_diary(event=event, owner_key=None, salience_score=0.1)

    assert seen["embedding"] == [0.2] * 4
    assert seen["projection"] == "proj-1"
    assert "陶艺" in seen["anchor_text"]


# =========================================================
# 2. 近期日记补召
# =========================================================


def test_append_diary_recall_adds_recent_and_drops_old(monkeypatch):
    retriever = MemoryRetriever(db=None)
    recent = _result("d-recent", "用户：我最近在学陶艺", datetime.now(UTC) - timedelta(days=1))
    old = _result("d-old", "用户：两年前学过陶艺", datetime.now(UTC) - timedelta(days=60))

    seen_opts = {}

    def _fake_deep(self, query, owner_key, options):
        seen_opts["views"] = tuple(options.view_names or ())
        seen_opts["days"] = options.time_range_days
        return [recent, old]

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _fake_deep)

    # 2026-11-15：日记补召已收窄到回顾/自我指涉类查询；本用例测的是
    # 「补召的时间窗与上限」，故显式标注为回顾类意图，而非依赖关键词分类。
    plan = replace(
        MemoryRecallPolicy.build("捏泥巴还顺利吗", OWNER), intent="reflection"
    )
    out = MemoryRetriever._append_diary_recall(
        retriever, "捏泥巴还顺利吗", OWNER, RetrievalOptions(top_k=12), plan, []
    )

    assert seen_opts["views"] == ("diary",)
    assert seen_opts["days"] == MemoryRetriever._DIARY_SUPPLEMENT_DAYS
    # 时间窗在聚合处兜底：窗口外的 diary 即使被通道召回也不进结果
    assert [x.memory_id for x in out] == ["d-recent"]
    assert out[0].metadata.get("recall_segment") == "diary_supplement"


def test_append_diary_recall_skipped_when_view_already_has_diary(monkeypatch):
    retriever = MemoryRetriever(db=None)

    def _boom(*a, **k):
        raise AssertionError("视图已含 diary 时不应再补召")

    monkeypatch.setattr(MemoryRetriever, "_system2_deep_search", _boom)
    plan = MemoryRecallPolicy.build("我昨天做了什么", OWNER)
    assert "diary" in plan.views  # 时间类意图本来就看 diary

    out = MemoryRetriever._append_diary_recall(
        retriever, "我昨天做了什么", OWNER, RetrievalOptions(top_k=12), plan, []
    )
    assert out == []


# =========================================================
# 3. 问法向量：节点 id 必须先解析成 user_memory.id（外键要求）
# =========================================================


def test_upsert_question_vectors_resolves_node_id_to_pg_id(monkeypatch):
    """回归（2026-11-10 真实走查事故）：FULL/SUMMARY 传的是图节点 id，
    直接插入问法表会违反外键且被静默吞掉——必须先解析成 PG 行 id。"""
    from internal.service.memory.memory_anchor_service import MemoryAnchorService

    node_id = "5e423a69-8e6c-42da-873f-95a02d7b427e"
    pg_id = "ce6db951-c0e1-4c4c-9843-f20f717a4286"
    executed: list[tuple[str, dict]] = []

    class _Session:
        def execute(self, sql, params):
            executed.append((str(sql), dict(params)))

            class _R:
                @staticmethod
                def scalar():
                    return pg_id
            return _R()

        def commit(self):
            pass

        def rollback(self):
            pass

    class _DB:
        session = _Session()

    class _Emb:
        @staticmethod
        def embed_documents(texts):
            return [[0.1] * 1536 for _ in texts]

    class _Svc:
        embeddings = _Emb()

    monkeypatch.setattr(
        "app.http.asgi_app._get_service", staticmethod(lambda cls: _Svc())
    )
    import internal.extension.database_extension as _dbext

    monkeypatch.setattr(_dbext, "db", _DB())

    MemoryAnchorService()._upsert_question_vectors(node_id, OWNER, ["车胎还跑气吗？"])

    inserts = [(s, p) for s, p in executed if "INSERT INTO user_memory_question_embedding" in s]
    assert inserts, "应当写问法向量"
    assert inserts[0][1]["m"] == pg_id, "问法表外键必须写 user_memory.id，不是节点 id"


def test_append_diary_recall_caps_at_twenty(monkeypatch):
    """回归：补召条数上限 20（曾为 5，导致目标进不了 rerank，真实走查只 60%）。"""
    retriever = MemoryRetriever(db=None)
    many = [
        _result(f"d{i}", f"日记 {i}", datetime.now(UTC) - timedelta(hours=i))
        for i in range(40)
    ]

    monkeypatch.setattr(
        MemoryRetriever, "_system2_deep_search", lambda self, q, o, opts: list(many)
    )
    plan = replace(
        MemoryRecallPolicy.build("猫又拆家了咋办", OWNER), intent="reflection"
    )
    out = MemoryRetriever._append_diary_recall(
        retriever, "猫又拆家了咋办", OWNER, RetrievalOptions(top_k=12), plan, []
    )
    assert len(out) == 20


def test_upsert_question_vectors_writes_admin_owner_columns(monkeypatch):
    """回归（2026-11-11）：admin/agent 主体也要有问法向量，且归属列写对。

    此前 `_upsert_question_vectors` 对 admin 直接 return（表只有 owner_account_id），
    管理端与 Agent 对话因此缺一整条语义通道（实测 admin 记忆 qvec_rows=0）。
    """
    from internal.service.memory.memory_anchor_service import MemoryAnchorService

    node_id = "5e423a69-8e6c-42da-873f-95a02d7b427e"
    pg_id = "ce6db951-c0e1-4c4c-9843-f20f717a4286"
    admin_id = "a2c88e02-7afd-4da3-9c55-4aea4d238c49"
    agent_id = "1428df17-a5ab-4c04-94a0-870ba029ad3b"
    executed: list[tuple[str, dict]] = []

    class _Session:
        def execute(self, sql, params):
            executed.append((str(sql), dict(params)))

            class _R:
                @staticmethod
                def scalar():
                    return pg_id
            return _R()

        def commit(self):
            pass

        def rollback(self):
            pass

    class _DB:
        session = _Session()

    class _Emb:
        @staticmethod
        def embed_documents(texts):
            return [[0.1] * 1536 for _ in texts]

    class _Svc:
        embeddings = _Emb()

    monkeypatch.setattr(
        "app.http.asgi_app._get_service", staticmethod(lambda cls: _Svc())
    )
    import internal.extension.database_extension as _dbext

    monkeypatch.setattr(_dbext, "db", _DB())

    owner_key = f"admin:{admin_id}:{agent_id}"
    MemoryAnchorService()._upsert_question_vectors(node_id, owner_key, ["活动还空着吗？"])

    inserts = [(s, p) for s, p in executed if "INSERT INTO user_memory_question_embedding" in s]
    assert inserts, "admin 主体也必须写问法向量"
    params = inserts[0][1]
    assert params["ot"] == "admin"
    assert params["oa"] is None
    assert str(params["oadm"]) == admin_id
    assert str(params["oag"]) == agent_id
