"""记忆系统清理链路不变量（2026-10-12 清理 NILL 记忆时发现的三处缺口）。

1. **agent_curated 写 is_active**（见 test_ledger_writer_admin_subject 的同名用例）；
2. **Digest 各段必须过滤 is_active**：软删的记忆不得继续出现在摘要里；
3. **删除后派生画像必须重同步**：Trait/Preference 的来源情景被删后一起失效，
   否则已删记忆会通过画像节点继续渲染进 Digest；
4. **陈旧画像清理**：来源全失效的画像节点在重同步时被标记 inactive。
"""
from uuid import uuid4

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.service.memory.memory_governor import MemoryGovernor
from internal.service.memory.profile_graph import ProfileGraphService


class _Session:
    def __init__(self, sink, records=None):
        self._sink = sink
        self._records = list(records or [])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, cypher, parameters=None, **binds):
        params = dict(parameters or {})
        params.update(binds)
        self._sink.append((cypher, params))
        return self

    def single(self):
        return None

    def __iter__(self):
        return iter(self._records)

    def consume(self):
        return self


class _Driver:
    def __init__(self, records=None):
        self.calls = []
        self._records = records

    def session(self):
        return _Session(self.calls, self._records)


# =========================================================
# 删除 → 派生画像重同步
# =========================================================


def test_sync_profile_after_delete_only_for_user_owner(monkeypatch):
    """用户主体删除后重同步画像；admin 主体不触发（画像/Digest 属用户面读路径）。"""
    synced: list[str] = []

    class _Profile:
        def __init__(self, neo4j_driver=None):
            pass

        def sync_from_explicit_episodes(self, user_id):
            synced.append(user_id)
            return {}

    monkeypatch.setattr(
        "internal.service.memory.profile_graph.ProfileGraphService", _Profile
    )

    gov = MemoryGovernor(neo4j_driver=_Driver())
    gov._sync_profile_after_delete(str(uuid4()))
    assert len(synced) == 1

    gov._sync_profile_after_delete(MemoryOwnerKey.for_admin(uuid4()).to_key())
    assert len(synced) == 1


def test_soft_delete_triggers_profile_resync(monkeypatch):
    """软删主流程必须调用画像重同步（否则已删记忆经画像继续进 Digest）。"""
    gov = MemoryGovernor(neo4j_driver=_Driver())
    monkeypatch.setattr(gov, "_verify_owner", lambda *a, **k: True)
    monkeypatch.setattr(gov, "_delete_pgvector_row", lambda *a, **k: None)
    monkeypatch.setattr(gov, "_clear_user_cache", lambda *a, **k: None)
    monkeypatch.setattr(gov, "_enter_recycle_bin", lambda *a, **k: None)
    resynced: list[str] = []
    monkeypatch.setattr(gov, "_sync_profile_after_delete", resynced.append)

    assert gov.soft_delete_memory(memory_id="m-1", owner_key=str(uuid4())) is True
    assert len(resynced) == 1


# =========================================================
# Digest 各段过滤 is_active
# =========================================================


def _digest_with_driver(monkeypatch):
    """DigestManager 的 Neo4j 驱动经 current_app/模块级 get_driver 解析（非构造注入），
    测试直接替换实例的 `_get_driver`，避开宿主 app 上下文里可能存在的真实驱动。"""
    from internal.service.memory.digest_manager import DigestManager

    driver = _Driver()
    manager = DigestManager(redis_client=None)
    monkeypatch.setattr(manager, "_get_driver", lambda: driver)
    return manager, driver


def test_digest_fetches_exclude_inactive_nodes(monkeypatch):
    """任务 / 实体画像 / 显式陈述三段查询都必须带 is_active 过滤。

    历史缺口（2026-10-12 实测）：软删 113 条情景后，Digest 仍渲染出已删内容
    （「每天22:00汇总…」），因为这几段只按 storage_tier/type 过滤。
    2026-10-20：近期事件段已改为一句日记指引（不再查 Episode），故从本用例移除。
    """
    manager, driver = _digest_with_driver(monkeypatch)
    user_id = str(uuid4())

    manager._fetch_tasks(user_id)
    manager._fetch_entity_profile(user_id)
    manager._fetch_explicit_memories(user_id)

    assert driver.calls, "三段查询都应发起 Cypher"
    for cypher, _params in driver.calls:
        assert "is_active <> false" in cypher, f"缺少 is_active 过滤: {cypher[:80]}"


# =========================================================
# 陈旧画像清理
# =========================================================


def test_sync_prunes_profile_nodes_with_no_active_source():
    """来源情景全部失效的 Trait/Preference 必须被标记 inactive（保守口径）。"""
    driver = _Driver(records=[])
    service = ProfileGraphService(neo4j_driver=driver)

    service.sync_from_explicit_episodes(str(uuid4()))

    prune_calls = [
        (cypher, params)
        for cypher, params in driver.calls
        if "SET n.is_active = false" in cypher and "n.archived_at" in cypher
    ]
    assert len(prune_calls) == 1
    cypher, params = prune_calls[0]
    # 保守口径：只处理 sources 非空且无一来源活跃的节点
    assert "size(coalesce(n.sources, [])) > 0" in cypher
    assert "all(src IN coalesce(n.sources, []) WHERE NOT src IN $active_ids)" in cypher
    assert params["active_ids"] == []
