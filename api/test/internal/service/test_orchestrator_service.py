"""统一路由入口测试：Conductor 是唯一决策引擎。

旧 TaskClassifier/TaskPlanner 链路已删除；本文件只验证：
- Conductor 决策被消费；
- 工具子集仍由 OrchestratorService 唯一填充；
- Conductor 内部 fallback / 抛错都落到简单安全回退并写 routing_log；
- 保留的两个全局安全开关（多 Agent / 自动深度思考）仍然生效。
"""
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from internal.entity.orchestrator_entity import ExecutionMode, RoutingDecision
from internal.service.orchestrator_service import OrchestratorService


class _Flags:
    def __init__(self, disabled=None):
        self.disabled = set(disabled or [])

    def is_enabled(self, code):
        return code not in self.disabled


class _Conductor:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.called = False
        self.kwargs = None

    def decide(self, query, **kwargs):
        self.called = True
        self.kwargs = kwargs
        if self.exc is not None:
            raise self.exc
        return dict(self.result or {})


class _ToolSubsetBuilder:
    def __init__(self):
        self.build_called = False

    def build(self, account_id, *, agent_pool=None, **kwargs):
        # agent_pool 是 2026-12-05 结构修复新增的透传参数（让 ToolPolicyFilter 的
        # `agent_pool_not_allowed` 规则从死代码变成活代码）。替身接受它并记录，
        # 便于断言「参数真的传下来了」，而不是默默吞掉（中间层丢字段高发点）。
        self.build_called = True
        self.last_agent_pool = agent_pool
        return {
            "candidates": [
                {
                    "name": "tool_a",
                    "source_type": "builtin",
                    "provider_id": "test",
                    "description": "test tool",
                }
            ]
        }

    def build_ranked_subset(self, candidates, max_tool_count=5):
        return {
            "selected_tools": list(candidates)[:max_tool_count],
            "backup_tools": [],
            "filtered_out_tools": [],
        }


class _RoutingLogService:
    def __init__(self):
        self.finalized = []
        self.created = []

    def create_pending(self, **kwargs):
        self.created.append(kwargs)
        return SimpleNamespace(id="log-created")

    def finalize(self, routing_log_id, **kwargs):
        self.finalized.append((routing_log_id, kwargs))

    def list_user_items(self, **_kwargs):
        return {"items": [], "total": 0}


def _decision_dict(**overrides):
    base = {
        "intent": "general_qa",
        "complexity": "simple",
        "execution_mode": ExecutionMode.DIRECT_ANSWER.value,
        "reason": "conductor decided",
        "cost_policy": {"allowed": True},
    }
    base.update(overrides)
    return base


def test_conversation_summary_is_passed_to_conductor():
    """指挥官必须拿到会话事实：否则「上一轮你列出的文件」会被判成需澄清/拒绝。"""
    conductor = _Conductor(result=_decision_dict())
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
    )

    service.decide(
        "上一轮你列出的第一个文件是什么",
        conversation_summary="用户：列出文件中心根目录\n助手：1. 产物\n2. _ref_doc.txt",
    )

    assert conductor.kwargs["conversation_summary"] == (
        "用户：列出文件中心根目录\n助手：1. 产物\n2. _ref_doc.txt"
    )


def test_blank_conversation_summary_becomes_none():
    """空摘要不传 None 之外的占位文本，避免指挥官 prompt 出现空小节。"""
    conductor = _Conductor(result=_decision_dict())
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
    )

    service.decide("你好", conversation_summary="   ")

    assert conductor.kwargs["conversation_summary"] is None


def test_conversation_summary_falls_back_to_history_lookup(monkeypatch):
    """未显式传摘要时，决策入口自己取最近几轮（OpenAPI/微信/WebApp 等入口共用）。"""
    from langchain_core.messages import AIMessage, HumanMessage

    from internal.core.context.orchestrator import ContextOrchestrator

    conductor = _Conductor(result=_decision_dict())
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
        db=object(),
    )
    monkeypatch.setattr(
        ContextOrchestrator,
        "build_history",
        lambda self, **_kwargs: [
            HumanMessage(content="列出文件"),
            AIMessage(content="1. 产物"),
        ],
    )

    service.decide("上一轮第一个文件是什么", conversation_id="conv-1")

    assert "产物" in conductor.kwargs["conversation_summary"]


def test_explicit_conversation_summary_skips_history_lookup(monkeypatch):
    """主对话已构建上下文时不得重复查库（同一次请求只有一次上下文读取）。"""
    from internal.core.context.orchestrator import ContextOrchestrator

    def _should_not_be_called(self, **_kwargs):
        raise AssertionError("显式摘要存在时不应再查历史")

    conductor = _Conductor(result=_decision_dict())
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
        db=object(),
    )
    monkeypatch.setattr(ContextOrchestrator, "build_history", _should_not_be_called)

    service.decide(
        "你好",
        conversation_id="conv-1",
        conversation_summary="用户：你好",
    )

    assert conductor.kwargs["conversation_summary"] == "用户：你好"


def test_orchestrator_disabled_returns_direct_answer_without_calling_conductor():
    conductor = _Conductor(result=_decision_dict())
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags({"ENABLE_ORCHESTRATOR"}),
    )

    decision = service.decide("帮我分析一下市场")

    assert conductor.called is False
    assert decision.intent == "fallback"
    assert decision.execution_mode == ExecutionMode.DIRECT_ANSWER.value
    assert decision.reason == "feature_flag_disabled"


def test_conductor_decision_is_used_and_tool_subset_filled_by_orchestrator():
    conductor = _Conductor(
        result=_decision_dict(
            execution_mode=ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value,
            cost_policy={"allowed": True, "max_tool_count": 1},
        )
    )
    tool_builder = _ToolSubsetBuilder()
    routing_log = _RoutingLogService()
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
        tool_subset_builder=tool_builder,
        routing_log_service=routing_log,
    )

    decision = service.decide(
        "查一下资料",
        routing_log_id="log-1",
        account_id="00000000-0000-0000-0000-000000000001",
    )

    assert conductor.called is True
    assert decision.execution_mode == ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value
    assert [t["name"] for t in decision.tool_subset["selected_tools"]] == ["tool_a"]
    assert routing_log.finalized[0][0] == "log-1"
    assert routing_log.finalized[0][1]["status"] == "success"
    assert routing_log.finalized[0][1]["fallback_reason"] is None


def test_conductor_internal_fallback_is_marked_as_fallback():
    conductor = _Conductor(
        result={
            "intent": "fallback",
            "complexity": "simple",
            "execution_mode": ExecutionMode.DIRECT_ANSWER.value,
            "reason": "指挥官回退: exception: boom",
            "cost_policy": {"allowed": True},
        }
    )
    routing_log = _RoutingLogService()
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
        routing_log_service=routing_log,
    )

    decision = service.decide("复杂任务", routing_log_id="log-2")

    assert decision.intent == "fallback"
    assert decision.execution_mode == ExecutionMode.DIRECT_ANSWER.value
    assert decision.tool_subset["selected_tools"] == []
    assert routing_log.finalized[0][1]["status"] == "fallback"
    assert "指挥官回退" in routing_log.finalized[0][1]["fallback_reason"]


def test_conductor_exception_uses_simple_safe_fallback():
    conductor = _Conductor(exc=RuntimeError("model down"))
    routing_log = _RoutingLogService()
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
        routing_log_service=routing_log,
    )

    decision = service.decide("任意问题", routing_log_id="log-3")

    assert decision.intent == "fallback"
    assert decision.execution_mode == ExecutionMode.DIRECT_ANSWER.value
    assert "conductor_exception" in decision.reason
    assert routing_log.finalized[0][1]["status"] == "fallback"
    assert "conductor_exception" in routing_log.finalized[0][1]["fallback_reason"]


def test_conductor_exception_for_time_sensitive_query_uses_tool_agent(monkeypatch):
    """Conductor 挂掉时，时效性查询也不能退化成“没有联网权限”的直答。"""
    monkeypatch.setattr(
        "internal.service.conductor_service.resolve_valid_agent_pools",
        lambda: {"general"},
    )
    conductor = _Conductor(exc=RuntimeError("model down"))
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
    )

    decision = service.decide("今天的新闻")

    assert decision.execution_mode == ExecutionMode.SINGLE_AGENT.value
    assert decision.needs_tools is True
    assert decision.agent_subset["selected_agents"][0]["description"] == "今天的新闻"
    assert "web_search" in decision.agent_subset["selected_agents"][0]["required_capabilities"]
    assert "conductor_exception" in decision.reason


def test_multi_agent_flag_is_passed_to_conductor_as_planning_input():
    """多 Agent 开关是 Conductor 的规划输入，不再由执行层事后改写计划。"""
    conductor = _Conductor(
        result=_decision_dict(
            execution_mode=ExecutionMode.MULTI_AGENT_PARALLEL.value,
            needs_multi_agent=True,
        )
    )
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags({"ENABLE_MULTI_AGENT_EXECUTION"}),
    )

    decision = service.decide("分析市场并写报告")

    assert conductor.kwargs["allow_multi_agent"] is False
    # 编排器会把 multi_agent_parallel 归一成「主代理派单」（见 decide 中的
    # 「路由归一」段：并行统一交主代理 spawn_subagent，保持单一并行路径）。
    # 断言的是**归一后的终态**，不是 Conductor 替身的原始返回。
    assert decision.execution_mode == ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value
    assert decision.needs_multi_agent is False


def test_multi_agent_flag_enabled_passes_true_to_conductor():
    conductor = _Conductor(
        result=_decision_dict(execution_mode=ExecutionMode.SINGLE_AGENT.value)
    )
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
    )

    service.decide("分析市场并写报告")

    assert conductor.kwargs["allow_multi_agent"] is True


def test_reasoning_effort_is_no_longer_capped_by_legacy_flag():
    conductor = _Conductor(
        result=_decision_dict(
            execution_mode=ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value,
            reasoning_effort="high",
        )
    )
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
    )

    decision = service.decide("帮我做一个复杂方案")

    assert decision.reasoning_effort == "high"


def test_tool_pool_retrieval_flag_disabled_skips_tool_selection():
    conductor = _Conductor(
        result=_decision_dict(
            execution_mode=ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value,
            cost_policy={"allowed": True, "max_tool_count": 3},
        )
    )
    tool_builder = _ToolSubsetBuilder()
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags({"ENABLE_TOOL_POOL_RETRIEVAL"}),
        tool_subset_builder=tool_builder,
    )

    decision = service.decide("查资料")

    assert decision.tool_subset["selection_reason"] == "feature_flag_disabled"
    assert tool_builder.build_called is False


def test_routing_log_created_and_finalized_when_not_provided():
    conductor = _Conductor(result=_decision_dict())
    routing_log = _RoutingLogService()
    service = OrchestratorService(
        conductor_service=conductor,
        feature_flag_service=_Flags(),
        routing_log_service=routing_log,
    )

    service.decide("你好", account_id="00000000-0000-0000-0000-000000000001")

    assert routing_log.created
    assert routing_log.finalized[0][0] == "log-created"


def test_routing_decision_dumps_stable_dict():
    decision = RoutingDecision(
        intent="general_qa",
        complexity="simple",
        execution_mode=ExecutionMode.DIRECT_ANSWER.value,
    )
    payload = decision.to_dict()

    assert payload["execution_mode"] == ExecutionMode.DIRECT_ANSWER.value
    assert payload["reasoning_effort"] == "medium"


class TestSocialQuerySkipsToolSelectionLlm:
    """寒暄/纯社交查询必须跳过工具语义选择（省一次 LLM 调用）。

    ## 实测数据（2026-11-30 生产）

    「你好，用一句话介绍你自己」总耗时 **58.3s**，逐段插桩发现：
    - `build_tool_subset` = **9.17s**（关键词完全未命中 → 走 LLM 语义选择）
    - LLM 本身只需 2.6s

    用户只是打个招呼，不该为「选工具」付 9 秒。
    根因：`select_tools_with_ranking` 的「完全未命中」分支必调 LLM，
    而寒暄必然完全未命中（没有工具会匹配「你好」）。

    注意口径：只有**纯社交**（剥掉问候/确认外壳后为空）才跳过。
    「你好，用一句话介绍你自己」含实际请求，仍走正常选择——
    这是正确的，不能一刀切。

    ## 修复的口径（2026-12-05 修正）

    **不能**用 `rule_need().skip` 判「不需要工具」：`rule_need` 判的是
    「是否需要个人记忆」，纯外部事实（新闻/天气）也会 skip=True，
    而这类查询恰恰最需要 web_search。实测事故：
    `rule_need("搜一下最新 AI 新闻")` → `need=none` → 整个工具选择被跳过
    → TOP3 全是 current_time/ledger/read_document，web_search 完全没进候选。

    语义权威改为 `recall_gate.is_pure_social()`（判「是否需要**任何工具**」）。
    """

    def _service(self, monkeypatch):
        from internal.service.orchestrator_service import OrchestratorService

        service = OrchestratorService.__new__(OrchestratorService)
        service.db = None
        service.feature_flag_service = None
        service.tool_subset_builder = MagicMock()
        service.tool_subset_builder.build.return_value = {"candidates": [{"id": "t1"}]}
        service.tool_subset_builder.build_ranked_subset.return_value = {
            "selected_tools": [{"name": "t1"}],
            "backup_tools": [],
            "filtered_out_tools": [],
        }
        service._attach_tool_awareness = lambda subset, candidates, near_miss, **_kwargs: subset
        return service

    def test_greeting_does_not_call_tool_selector(self):
        service = self._service(None)
        selector = MagicMock()
        selector.select_tools_with_ranking.return_value = {"selected": [], "near_miss": []}
        service.tool_selector_service = selector

        # 用「纯寒暄」而非「你好，介绍一下你自己」：后者含实际请求
        # （rule_need 判 None），仍应正常走工具选择——那是正确的，不能跳过。
        service.build_tool_subset(account_id=uuid4(), query="你好")

        selector.select_tools_with_ranking.assert_not_called()

    def test_thanks_does_not_call_tool_selector(self):
        service = self._service(None)
        selector = MagicMock()
        selector.select_tools_with_ranking.return_value = {"selected": [], "near_miss": []}
        service.tool_selector_service = selector

        service.build_tool_subset(account_id=uuid4(), query="谢谢")

        selector.select_tools_with_ranking.assert_not_called()

    def test_real_task_still_calls_tool_selector(self):
        """真实任务不能被误跳过（保证修复没有一刀切）。"""
        service = self._service(None)
        selector = MagicMock()
        selector.select_tools_with_ranking.return_value = {
            "selected": [{"source_type": "builtin", "provider_id": "p", "tool_name": "t1"}],
            "near_miss": [],
        }
        service.tool_selector_service = selector
        service._merge_llm_selection_with_ranked = (
            lambda candidates, selected, max_tools: {"selected_tools": selected}
        )

        service.build_tool_subset(
            account_id=uuid4(), query="帮我算一下80平米刷漆要多少漆"
        )

        selector.select_tools_with_ranking.assert_called_once()

    @pytest.mark.parametrize(
        "query",
        [
            # ⚠️ 2026-12-05 回归：纯外部事实必须走工具选择，否则 web_search 永远上不了场
            "搜一下最新 AI 新闻",
            "帮我搜索最新的 AI 新闻",
            "看看今天的热搜",
            "今天上海天气怎么样",
        ],
    )
    def test_external_fact_query_still_calls_tool_selector(self, query):
        """纯外部事实（news/weather）不能被当寒暄跳过。

        `rule_need` 对这些查询返回 `need=none`（不需要个人记忆），
        但工具侧必须继续选择——它们的正确答案来自 web_search。
        """
        service = self._service(None)
        selector = MagicMock()
        selector.select_tools_with_ranking.return_value = {
            "selected": [{"source_type": "builtin", "provider_id": "p", "tool_name": "web_search"}],
            "near_miss": [],
        }
        service.tool_selector_service = selector
        service._merge_llm_selection_with_ranked = (
            lambda candidates, selected, max_tools: {"selected_tools": selected}
        )

        service.build_tool_subset(account_id=uuid4(), query=query)

        selector.select_tools_with_ranking.assert_called_once()
