"""无预算深检（deep recall）：用户显式要求翻记忆时的策略不变量。

触发语（2026-11-14 用户需求）：用户直接指出系统没记住、或要求仔细想
——「你是不是忘了」「再仔细想想」「我说过什么」。此时：

1. **不得用常规预算截断**（2.5–10s 会等于「让你想，只想了 2.5 秒」）；
2. **全域检索**：tier 扩到 cold，冷层召回量从 3 放大到 10；
3. **抽热**：命中冷层的记忆升回 hot（用户明确要它 = 长期相关）；
4. 普通提问**绝不**进入这一档（否则每次都 20s，进度条会很难看）。
"""

from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "query,expected",
    [
        ("你是不是忘了我说的事", True),
        ("小钰你忘了吗，我上次说的", True),
        ("再仔细想想我的车牌", True),
        ("好好想想我之前提过什么", True),
        ("翻一下以前的记录", True),
        ("我说过我喜欢什么来着", True),
        # 普通提问：绝不能进深回忆档
        ("我住在哪里", False),
        ("我最喜欢喝什么", False),
        ("帮我写个快速排序", False),
        ("今天有什么新闻", False),
        ("", False),
    ],
)
def test_is_deep_recall_markers(query, expected):
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    assert MemoryRecallPolicy.is_deep_recall(query) is expected


def test_plan_enables_cold_and_larger_cold_top_k():
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    plan = MemoryRecallPolicy.build("你是不是忘了我的车牌号")

    assert plan.deep_recall is True
    assert plan.allow_cold is True, "深回忆必须允许查冷层"
    assert plan.cold_priority is True, "深回忆必须冷层优先（否则只翻 hot/warm）"
    assert plan.cold_top_k == 10, "冷层召回量要放大（默认 3 太少）"


def test_plan_keeps_defaults_for_normal_queries():
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    plan = MemoryRecallPolicy.build("我最喜欢喝什么")

    assert plan.deep_recall is False
    assert plan.cold_priority is False
    assert plan.cold_top_k == 3


def test_budget_is_raised_for_deep_recall():
    from internal.service.memory.recall_policy import (
        DEEP_RECALL_BUDGET_SECONDS,
        GENERAL_RECALL_BUDGET_SECONDS,
        MemoryRecallPolicy,
    )

    deep = MemoryRecallPolicy.build("再仔细想想我上次说的")
    normal = MemoryRecallPolicy.build("我住在哪里")

    assert (
        MemoryRecallPolicy.recall_budget_for_plan(deep) == DEEP_RECALL_BUDGET_SECONDS
    )
    assert MemoryRecallPolicy.recall_budget_for_plan(normal) == GENERAL_RECALL_BUDGET_SECONDS
    assert DEEP_RECALL_BUDGET_SECONDS > GENERAL_RECALL_BUDGET_SECONDS


def test_with_query_recomputes_deep_recall():
    """追问经指代消解后若变成「你是不是忘了…」，plan 必须跟着升级为深回忆。"""
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    plan = MemoryRecallPolicy.build("那条线住哪方便")
    upgraded = MemoryRecallPolicy.with_query(plan, "你是不是忘了我上次说的那条线")

    assert upgraded.deep_recall is True


def test_deep_recall_reuses_existing_reconsolidate():
    """抽热必须复用既有 `reconsolidate_cold_nodes`，不能再写一套 tier 提升。

    既有实现还做「显著性 +0.1」与「PG 投影 tier 同步」，只改图节点 storage_tier
    会让两边不一致（常规召回读 PG 侧 tier 时仍看到 cold）。
    """
    import inspect

    from internal.service.memory import retriever as retriever_mod
    from internal.service.memory.ledger_writer import LedgerWriter

    assert hasattr(LedgerWriter, "reconsolidate_cold_nodes")
    src = inspect.getsource(retriever_mod.MemoryRetriever.retrieve)
    assert "reconsolidate_cold_nodes" in src, (
        "深回忆必须在 retrieve 里调用 reconsolidate_cold_nodes（复用），"
        "而不是在 touch_memory_access 里另写 tier CASE"
    )
    # 反证：touch_memory_access 不再有 promote_cold 参数（避免第二套）
    from internal.service.memory import ledger_writer as lw_mod

    assert "promote_cold" not in inspect.getsource(lw_mod.touch_memory_access)
