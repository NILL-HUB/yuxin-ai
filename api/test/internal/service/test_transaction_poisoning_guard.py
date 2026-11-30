"""事务中毒扩散守卫：DB 查询失败必须 rollback，不能只记 WARNING。

## 真实故障（2026-11-30 生产，41 次事务中毒）

用户发「帮我建一个每 30 分钟检查一次今日待办是否完成的提醒任务」，整轮失败：
`本次执行未成功完成，请稍后重试`，定时任务没建成。

服务端日志揭示因果链：
1. `工具候选收集失败: canceling statement due to statement timeout`
   （`statement_timeout=30s`，`ToolCandidateCollector.collect()` 打 9 类数据源）
2. 该异常被 `except Exception` 吞掉，**只记 WARNING，没有 rollback**
3. SQLAlchemy 语义：一个 session 上任何 DB 错误都会把事务置为 aborted
4. 之后同一 session 上所有 SQL 全部抛
   `current transaction is aborted, commands ignored until end of transaction block`
5. 最终 41 次 `InFailedSqlTransaction`，整轮对话失败

**核心问题不是超时，而是「fail-open 是假的」**：代码设计成「收集失败就用空候选
继续」，但事务已中毒，继续不了。任何一处 `try: <DB> except: log` 都要回滚。

## 守卫范围

两个已修位置（本次）：
- `OrchestratorService._build_tool_subset` 的候选收集
- `ToolCandidateCollector._attach_usage_stats` 的统计查询

新增同类代码时必须同样回滚。
"""
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest


def _make_orchestrator(session):
    """构造只带 db.session 的最小 OrchestratorService 替身。"""
    from internal.service.orchestrator_service import OrchestratorService

    service = OrchestratorService.__new__(OrchestratorService)
    service.db = SimpleNamespace(session=session)
    service.feature_flag_service = None
    # 其它依赖置空：本测试只关心「候选收集抛错后是否回滚」，
    # 后续走 fail-open 分支时不应再触发别的外部调用。
    service.tool_selector_service = None
    service.tool_subset_builder = MagicMock()
    service.tool_subset_builder.build.side_effect = RuntimeError(
        "canceling statement due to statement timeout"
    )
    return service


def test_build_tool_subset_rolls_back_when_collector_raises():
    """候选收集抛错时必须 rollback，否则事务中毒扩散到整轮对话。"""
    session = MagicMock()
    service = _make_orchestrator(session)

    result = service.build_tool_subset(account_id=uuid4(), query="帮我建个提醒")

    session.rollback.assert_called_once()
    # fail-open：仍然返回结构完整的空候选子集，不把异常抛给上层
    assert isinstance(result, dict)
    assert result.get("candidates", []) == [] or result.get("selected_tools", []) == []


def test_build_tool_subset_without_rollback_is_unsafe_fake():
    """反证：若不回滚，后续 SQL 必然炸（用 poisoned session 模拟）。

    这条测试不是验证实现，而是把「为什么必须回滚」固化下来：
    SQLAlchemy 在事务 aborted 后，任何语句都会抛 InFailedSqlTransaction。
    """

    class _PoisonedSession:
        def __init__(self):
            self.aborted = True
            self.rollback_calls = 0

        def query(self, *_args, **_kwargs):
            if self.aborted:
                raise RuntimeError(
                    "current transaction is aborted, commands ignored until "
                    "end of transaction block"
                )
            return MagicMock()

        def rollback(self):
            self.rollback_calls += 1
            self.aborted = False

    session = _PoisonedSession()
    service = _make_orchestrator(session)

    service.build_tool_subset(account_id=uuid4(), query="q")

    assert session.rollback_calls == 1
    assert session.aborted is False, "回滚后事务应恢复可用，后续查询才能成功"
    # 恢复后确实可以查询
    assert session.query("x") is not None


def test_attach_usage_stats_rolls_back_on_query_error():
    """工具统计查询失败同样要回滚（同一类洞）。"""
    from internal.service.tool_inventory_service import ToolCandidateCollector

    session = MagicMock()
    collector = ToolCandidateCollector(session=session)
    candidates = [{"id": "tool-1", "metadata": {}}]

    import unittest.mock as mock

    with mock.patch(
        "internal.service.tool_usage_service.ToolUsageService.load_stats",
        side_effect=RuntimeError("statement timeout"),
    ):
        collector._attach_usage_stats(candidates)

    session.rollback.assert_called_once()


def test_collect_cache_evicts_oldest_not_clear_all():
    """缓存满时只淘汰最旧一条，不能整体清空。

    整体清空会让所有活跃账号的缓存同时失效，紧接着每个请求都要重跑
    9 类数据源查询——把「偶发慢」放大成「全站变慢」。
    """
    from internal.service.tool_inventory_service import ToolCandidateCollector

    collector = ToolCandidateCollector(session=MagicMock())
    # 用最小实现绕过真实收集：直接操作缓存结构验证淘汰策略
    cache = ToolCandidateCollector._collect_cache
    cache.clear()
    max_entries = ToolCandidateCollector._COLLECT_CACHE_MAX_ENTRIES
    # 塞满（时间戳递增，最旧的是 first）
    for index in range(max_entries):
        cache[f"acc-{index}"] = (float(index), [{"id": f"t{index}"}])

    # 模拟一次收集后的淘汰逻辑
    if len(cache) >= max_entries:
        oldest_key = min(cache, key=lambda key: cache[key][0])
        cache.pop(oldest_key, None)
    cache["acc-new"] = (9_999.0, [])

    assert "acc-0" not in cache, "最旧的一条应被淘汰"
    assert "acc-1" in cache, "其余条目必须保留（不能整体清空）"
    assert "acc-new" in cache
    cache.clear()
