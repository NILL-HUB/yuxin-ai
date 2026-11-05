"""脑启发遗忘闭环：强化 / 层级聚合 / 召回可见性 / 清理落库。

覆盖 2026-11-05 修复的四个断链：
1. 召回只回写节点、不刷新边 → 边与使用无关地单调衰减；
2. 节点 tier 按边逐条 SET（last-write-wins）→ 一条陈旧实体边即可打入冷层；
3. 冷层只过滤 BM25，向量/图扩展/社区分支仍能召回「已遗忘」记忆；
4. 日记留存清理缺 owner 参数且不 commit → 清理从未生效。
"""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.model.memory_models import MemoryEdge, StorageTier
from internal.service.memory.hebbian_decay import HebbianDecay


class _FakeResult:
    def __init__(self, rows=None, single_row=None):
        self._rows = rows or []
        self._single = single_row

    def __iter__(self):
        return iter(self._rows)

    def single(self):
        return self._single

    def consume(self):
        return self


class _FakeSession:
    def __init__(self, applied_node_ids=None):
        self.calls = []
        self._applied = applied_node_ids or []

    def run(self, cypher, params=None, **kwargs):
        merged = {**(params or {}), **kwargs}
        self.calls.append((cypher, merged))
        if "RETURN n.node_id AS node_id" in cypher:
            return _FakeResult([{"node_id": nid} for nid in self._applied])
        if "RETURN count(n) AS touched" in cypher:
            return _FakeResult(single_row={"touched": 1})
        return _FakeResult()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeDriver:
    def __init__(self, applied_node_ids=None):
        self.session_obj = _FakeSession(applied_node_ids)

    def session(self):
        return self.session_obj


def _edge(source_id, target_id, *, weight, last_accessed_at):
    now = datetime.now(UTC)
    return MemoryEdge(
        source_id=source_id,
        target_id=target_id,
        relation_type="CONTAINS",
        weight=weight,
        last_accessed_at=last_accessed_at,
        cooccurrence_count=0,
        access_count=0,
        created_at=now,
    )


def test_batch_update_weights_takes_strongest_edge_per_node():
    """同一 Episode 的多条边必须聚合出最强 tier，而不是最后一条边说了算。"""
    now = datetime.now(UTC)
    ep = uuid4()
    entity_old = uuid4()
    entity_new = uuid4()
    edges = [
        _edge(ep, entity_old, weight=1.0, last_accessed_at=now),
        # 同一条 Episode 的陈旧边：权重必然衰减到 cold 区间
        _edge(
            ep,
            entity_new,
            weight=1.0,
            last_accessed_at=now.replace(year=now.year - 1),
        ),
    ]
    applied = [str(ep)]
    driver = _FakeDriver(applied_node_ids=applied)

    result = HebbianDecay().batch_update_weights(edges, driver)

    assert result["tier_counts"] == {"hot": 1, "warm": 0, "cold": 0}
    assert result["node_tiers"][str(ep)] == "hot"
    # Entity 不被写入 tier，也不出现在 node_tiers（避免镜像到 PG 时误伤）
    assert str(entity_old) not in result["node_tiers"]

    node_cypher, node_params = next(
        (c, p) for c, p in driver.session_obj.calls if "UNWIND $node_updates" in c
    )
    assert "MATCH (n:Episode" in node_cypher
    updates = node_params["node_updates"]
    ep_updates = [u for u in updates if u["node_id"] == str(ep)]
    assert len(ep_updates) == 1, "同一节点只能写入一次（先聚合后写）"
    assert ep_updates[0]["tier"] == "hot"


def test_touch_memory_access_reinforces_episode_edges():
    """召回命中必须刷新 Episode 出边的访问时间，赫布衰减才有「用」的输入。"""
    from internal.service.memory.ledger_writer import touch_memory_access

    driver = _FakeDriver()
    touched = touch_memory_access(
        driver, MemoryOwnerKey.for_user(uuid4()).to_key(), [str(uuid4())]
    )

    assert touched == 1
    statements = [c for c, _ in driver.session_obj.calls]
    assert any("n.last_accessed = $now" in c for c in statements)
    edge_cyphers = [c for c in statements if "r.last_accessed_at" in c]
    assert edge_cyphers, "必须回写边访问时间"
    assert all(":Episode" in c or ":Diary" in c for c in edge_cyphers)
    assert all("$user_id" in c for c in edge_cyphers), "边强化必须带主体约束"


def test_vector_recall_excludes_cold_tier(monkeypatch):
    """向量分支是召回主通道，必须按 hot/warm 过滤，否则遗忘等于没发生。"""
    from internal.service.embedding_table_router import EmbeddingTableRouter
    from internal.service.memory.retriever import MemoryRetriever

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
    )

    sql_text = " ".join(s for s, _ in db.session.statements)
    assert "storage_tier" in sql_text
    assert "'hot', 'warm'" in sql_text


def test_compute_node_tier_covers_orphan_memories_and_exemptions():
    """无关联记忆也必须按节点时间衰减；偏好类沿用强豁免。"""
    decay = HebbianDecay()
    now = datetime.now(UTC)

    old_40d = now - timedelta(days=40)
    old_100d = now - timedelta(days=100)
    # 90 天曲线：40 天未用 = warm（exp(-2)=0.135；cold 阈值 0.01）
    assert decay.compute_node_tier(None, old_40d, now=now) == StorageTier.WARM
    # 100 天未用 = cold（exp(-5)=0.0067）
    assert decay.compute_node_tier(None, old_100d, now=now) == StorageTier.COLD
    # preference 强豁免（×0.1）：exp(-0.05*0.1*40)=0.82 → hot
    assert decay.compute_node_tier("preference", old_40d, now=now) == StorageTier.HOT
    # 显著性调节：100 天 + salience=1 → λ_eff=0.025 → exp(-2.5)=0.082 → warm
    assert (
        decay.compute_node_tier(None, old_100d, now=now, salience_score=1.0)
        == StorageTier.WARM
    )
    # 最近使用：hot
    assert decay.compute_node_tier(None, now - timedelta(days=1), now=now) == StorageTier.HOT
    # 缺时间字段时宽容放行（按刚访问），不因数据缺失误降级
    assert decay.compute_node_tier(None, None, None, now=now) == StorageTier.HOT


def test_recallable_clause_covers_forgetting_and_invalidation():
    from internal.service.memory.retriever import MemoryRetriever

    clause = MemoryRetriever._recallable_clause("n")

    assert "n.storage_tier" in clause and "'hot', 'warm'" in clause
    assert "n.is_active" in clause
    assert "n.t_invalidated_at" in clause
    assert "superseded" in clause


def test_purge_expired_diary_binds_owner_and_commits(monkeypatch):
    """日记留存清理必须带主体参数并提交事务（历史实现两样都没做）。"""
    from internal.service.memory import consolidation_engine as mod

    owner_key = MemoryOwnerKey.for_user(uuid4()).to_key()
    driver = _FakeDriver()
    engine = mod.ConsolidationEngine(neo4j_driver=driver)
    captured = {}

    class _Session:
        def execute(self, statement, params):
            captured["pg"] = (
                str(statement),
                params,
            )

            class _Result:
                rowcount = 2

            return _Result()

        def commit(self):
            captured["committed"] = True

        def rollback(self):
            captured["rolled_back"] = True

    class _DB:
        session = _Session()

    monkeypatch.setattr(mod, "db", _DB())

    result = engine.purge_expired_diary(owner_key)

    # 三层各删 2 行（fake rowcount），raw/daily/weekly 分别执行
    assert result["deleted_rows"] == 6
    assert set(result["by_kind"]) == {"raw", "daily", "weekly"}
    assert captured.get("committed") is True
    assert captured.get("rolled_back") is None
    # 图删除必须绑定 owner 参数（历史缺陷：只绑 cutoff → ParameterMissing）
    delete_cyphers = [
        (c, p)
        for c, p in driver.session_obj.calls
        if "DETACH DELETE d" in c
    ]
    assert delete_cyphers, "应执行图节点删除"
    assert "user_id" in delete_cyphers[0][1], "图删除必须带主体参数"
