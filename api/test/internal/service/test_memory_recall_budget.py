"""记忆召回等待预算按指挥官复杂度分档的回归测试。

背景（2026-11-11）：召回在会话开始处已启动，注入点只决定「最多再等多久」。
固定 2.5s 对复杂任务偏短——多 Agent/长任务本身要跑很久，记忆多等几秒不可感知，
而复杂任务恰恰最依赖长期记忆。
"""

from internal.service.assistant_agent_service import _recall_wait_budget_for_complexity


def test_simple_keeps_short_budget():
    # 2026-12-19：查询理解改绑 DeepSeek 后放宽（simple 2.5→14s，避免截断 12s 查询理解）；
    # 实际召回完成即返回，不是固定等待。
    assert _recall_wait_budget_for_complexity("simple") == 14.0


def test_moderate_and_legacy_medium_share_the_general_budget():
    # 指挥官占位决策写的是 medium，必须与 moderate 同档
    assert _recall_wait_budget_for_complexity("moderate") == 17.0
    assert _recall_wait_budget_for_complexity("medium") == 17.0


def test_complex_widens_to_twenty_two_seconds():
    assert _recall_wait_budget_for_complexity("complex") == 22.0


def test_unknown_falls_back_to_plan_budget():
    # None / 空 / 未知值都必须返回 None，由 MemoryRecallHandle 用 plan 预算
    assert _recall_wait_budget_for_complexity(None) is None
    assert _recall_wait_budget_for_complexity("") is None
    assert _recall_wait_budget_for_complexity("unknown") is None


def test_case_and_whitespace_insensitive():
    assert _recall_wait_budget_for_complexity(" Complex ") == 22.0
