from unittest.mock import MagicMock, patch

from internal.entity.conductor_entity import ConductorAgentTask, ConductorMode, ConductorPlan
from internal.service.conductor_service import ConductorService


class _FakeCostPolicy:
    def build_policy(self, **kwargs):
        return {"allowed": True, "reason": "fake"}


def _service():
    return ConductorService(
        language_model_service=MagicMock(),
        cost_policy_service=_FakeCostPolicy(),
    )


def test_conductor_decide_leaves_tool_subset_to_orchestrator():
    """工具子集不在指挥官层构建（唯一权威入口是 OrchestratorService.build_tool_subset）。"""
    service = _service()
    plan = ConductorPlan(
        execution_mode=ConductorMode.SINGLE_AGENT.value,
        intent="analysis",
        complexity="medium",
        reason="test",
    )

    with patch.object(service, "plan", return_value=plan):
        decision = service.decide("查询", budget_level="normal", balance_credits=100)

    assert decision["tool_subset"] is None
    assert decision["cost_policy"]["allowed"] is True


def test_conductor_decide_passes_conversation_summary_to_plan():
    """decide 不能把会话摘要丢掉：它是指挥官判断指代的关键输入。"""
    service = _service()
    plan = ConductorPlan(
        execution_mode=ConductorMode.SINGLE_AGENT.value,
        intent="follow_up",
        complexity="simple",
        reason="test",
    )

    with patch.object(service, "plan", return_value=plan) as plan_mock:
        service.decide("上一轮的文件", conversation_summary="用户：列文件\n助手：产物")

    assert plan_mock.call_args.kwargs["conversation_summary"] == (
        "用户：列文件\n助手：产物"
    )


def test_conductor_should_not_depend_on_tool_selection():
    """指挥官只派活 + 定档位，永不接触工具清单：构造不再依赖工具选择组件。"""
    service = _service()

    assert not hasattr(service, "tool_subset_builder")
    assert not hasattr(service, "tool_selector_service")


def test_conductor_decide_handles_missing_cost_policy_service():
    service = ConductorService(
        language_model_service=MagicMock(),
        cost_policy_service=None,
    )
    plan = ConductorPlan(
        execution_mode=ConductorMode.DIRECT_ANSWER.value,
        intent="general_qa",
        complexity="simple",
        reason="test",
        direct_answer="ok",
    )

    with patch.object(service, "plan", return_value=plan):
        decision = service.decide("你好")

    assert decision["tool_subset"] is None
    assert decision["cost_policy"]["allowed"] is True


def test_conductor_repair_plan_includes_failure_feedback():
    service = _service()
    plan = ConductorPlan(
        execution_mode=ConductorMode.SINGLE_AGENT.value,
        intent="analysis",
        complexity="medium",
        reason="repair",
    )

    with patch.object(service, "plan", return_value=plan) as mock_plan:
        repaired = service.repair_plan(
            "分析数据",
            [{"task_id": "t1", "errors": ["agent_execution_failed"]}],
        )

    assert repaired.reason == "repair"
    assert "agent_execution_failed" in mock_plan.call_args.args[0]


def _fake_model(**kwargs):
    model = MagicMock()
    for key, value in kwargs.items():
        setattr(model, key, value)
    return model


def test_build_model_summary_reads_active_models_directly():
    """模型摘要直查 resource_pool_config（不再走向量索引快照），且 cost_tier 取真实档位。

    口径更新（2026-12-02 实现改为「按 model_type 分组配额」后本测试未同步）：
    - 不再调用 `.limit()`——改为一次查回全部可见类型，再在 Python 侧按
      `model_type` 分组各取前 `top_k`（见 `_build_model_summary` docstring）；
    - 因而「断言 limit 被调用」是过时口径，改为断言**没有**分页截断、
      且可见类型过滤已下推 SQL。
    """
    from internal.service import conductor_service as conductor_mod

    fake_model = _fake_model(
        id="m1",
        display_name="GPT-X",
        model_name="gpt-x",
        capabilities=["coding"],
        model_type="chat",
        tier="3",
    )
    query_chain = MagicMock()
    query_chain.filter.return_value = query_chain
    query_chain.order_by.return_value = query_chain
    query_chain.limit.return_value = query_chain
    query_chain.all.return_value = [fake_model]
    fake_db = MagicMock()
    fake_db.session.query.return_value = query_chain

    with patch("internal.extension.database_extension.db", fake_db):
        summary = conductor_mod._build_model_summary(top_k=5)

    assert summary == [
        {
            "model_id": "m1",
            "model_name": "GPT-X",
            "capabilities": ["coding"],
            "sub_pool": "coding",
            "cost_tier": "3",
            "model_type": "chat",
        }
    ]
    # 分组配额在 Python 侧完成：链式查询必须**不**调用 limit
    query_chain.limit.assert_not_called()
    # 可见类型过滤必须下推 SQL（否则 embedding/rerank 等内部资源也会被捞回来）
    query_chain.filter.assert_called_once()


def test_build_model_summary_degrades_to_empty_on_failure():
    from internal.service import conductor_service as conductor_mod

    fake_db = MagicMock()
    fake_db.session.query.side_effect = RuntimeError("boom")

    with patch("internal.extension.database_extension.db", fake_db):
        assert conductor_mod._build_model_summary() == []


def test_infer_model_sub_pool_by_capability_and_type():
    from internal.service import conductor_service as conductor_mod

    assert conductor_mod._infer_model_sub_pool(["coding"], "chat") == "coding"
    assert conductor_mod._infer_model_sub_pool(["research"], "chat") == "research"
    assert conductor_mod._infer_model_sub_pool([], "image_generation") == "creative"
    assert conductor_mod._infer_model_sub_pool(["anything"], "chat") == "general"


# ── 校验失败回喂重试（幻觉 agent_pool 不再让整任务退化为简单问答）──────


def _plan_with_hallucinated_pool() -> ConductorPlan:
    """结构合法但 agent_pool 为真正的幻觉值（不在注册表任何池定义中）→ 校验必失败。

    注意：不能用 "knowledge" 等 DB 注册表里真实存在的池——那些是**合法**的
    （历史 bug 正是硬编码白名单与注册表脱节把它们误判为非法）。
    """
    return ConductorPlan(
        execution_mode=ConductorMode.SINGLE_AGENT.value,
        intent="content_generation",
        complexity="medium",
        reason="bad",
        agents=[
            ConductorAgentTask(
                task_id="t1",
                title="做视频",
                description="把文档做成视频",
                agent_pool="writing_pool_not_exist",
                model_tier="2",
            )
        ],
    )


def test_resolve_valid_agent_pools_matches_registry():
    """合法池集合必须与 Agent 池注册表（含 DB 覆盖）严格同源——防「模型合法输出被判非法」回归。"""
    from internal.entity.agent_pool_entity import AgentSubPoolRegistry
    from internal.entity.conductor_entity import resolve_valid_agent_pools

    registry_names = {pool["name"] for pool in AgentSubPoolRegistry().list_pools()}
    assert resolve_valid_agent_pools() == registry_names


def test_validator_accepts_pool_name_from_registry():
    """注册表中真实存在的池名（含 DB 里的 knowledge 等）必须通过校验。"""
    from internal.entity.agent_pool_entity import AgentSubPoolRegistry
    from internal.entity.conductor_entity import ConductorPlanValidator

    pool_name = AgentSubPoolRegistry().list_pools()[0]["name"]
    plan = ConductorPlan(
        execution_mode=ConductorMode.SINGLE_AGENT.value,
        intent="content_generation",
        complexity="medium",
        reason="ok",
        agents=[
            ConductorAgentTask(
                task_id="t1",
                title="做视频",
                description="把文档做成视频",
                agent_pool=pool_name,
                model_tier="2",
            )
        ],
    )

    ok, err = ConductorPlanValidator.validate(plan)

    assert ok, err


def test_conductor_plan_retries_once_with_validation_feedback():
    """首次校验失败 → 把错误原因回喂模型重试一次；第二次合法则采用（不再回退）。"""
    service = _service()
    invalid = _plan_with_hallucinated_pool()
    valid = ConductorPlan(
        execution_mode=ConductorMode.DIRECT_ANSWER.value,
        intent="general_qa",
        complexity="simple",
        reason="good",
        direct_answer="好的",
    )
    feedback: list[str] = []

    def _fake_invoke_llm(**kwargs):
        feedback.append(kwargs.get("validation_error", ""))
        return object()

    service._invoke_llm = _fake_invoke_llm
    service._to_plan = lambda model: invalid if len(feedback) == 1 else valid

    plan = service.plan("把文档做成视频")

    assert plan is valid
    assert len(feedback) == 2
    assert "invalid agent_pool" in feedback[1]


def test_conductor_plan_falls_back_when_retry_also_invalid():
    """重试后仍校验失败 → 回退 fallback 计划，且只重试一次（不无限烧 token）。"""
    service = _service()
    invalid = _plan_with_hallucinated_pool()
    feedback: list[str] = []

    def _fake_invoke_llm(**kwargs):
        feedback.append(kwargs.get("validation_error", ""))
        return object()

    service._invoke_llm = _fake_invoke_llm
    service._to_plan = lambda model: invalid

    plan = service.plan("把文档做成视频")

    assert plan.intent == "fallback"
    assert plan.execution_mode == ConductorMode.DIRECT_ANSWER.value
    assert len(feedback) == 2


# ── 子代理身份：agent_id 全链传递与格式校验 ──────────────────────


def _plan_with_agent(agent_id: str) -> ConductorPlan:
    return ConductorPlan(
        execution_mode=ConductorMode.SINGLE_AGENT.value,
        intent="report",
        complexity="simple",
        reason="test",
        agents=[
            ConductorAgentTask(
                task_id="t1",
                title="导出报表",
                description="把上月数据导出为 xlsx",
                agent_pool="general",
                agent_id=agent_id,
            )
        ],
    )


def test_to_task_plan_preserves_agent_id():
    from uuid import uuid4

    agent_id = str(uuid4())
    task_plan = _service().to_task_plan(_plan_with_agent(agent_id))

    assert task_plan.items[0].agent_id == agent_id


def test_to_task_plan_falls_back_to_task_id_without_agent():
    task_plan = _service().to_task_plan(_plan_with_agent(""))

    assert task_plan.items[0].agent_id == "t1"


def test_validator_accepts_uuid_agent_id():
    from uuid import uuid4

    from internal.entity.conductor_entity import ConductorPlanValidator

    ok, err = ConductorPlanValidator.validate(_plan_with_agent(str(uuid4())))

    assert ok is True, err


def test_validator_rejects_invalid_agent_id():
    from internal.entity.conductor_entity import ConductorPlanValidator

    ok, err = ConductorPlanValidator.validate(_plan_with_agent("not-a-uuid"))

    assert ok is False
    assert "agent_id" in err


def test_evolved_app_plan_routes_matching_signature(monkeypatch):
    """回归：签名命中自进化 App 时，Conductor 直接派发给该 App（闭合进化回路）。"""
    from types import SimpleNamespace
    from uuid import uuid4

    app_id = uuid4()
    state = SimpleNamespace(source_signature="sig", app_id=app_id)
    app = SimpleNamespace(
        id=app_id,
        name="手冲滤杯选购对比",
        status="published",
        account_id=None,
        is_public=True,
        normalized_agent_metadata={
            "evolution_managed": True,
            "model_tier": "standard",
            "primary_pool": "general",
            "risk_level": "safe",
        },
    )

    class _Query:
        def __init__(self, row):
            self.row = row

        def filter(self, *_args, **_kwargs):
            return self

        def first(self):
            return self.row

    class _Session:
        def query(self, model):
            if getattr(model, "__name__", "") == "AgentEvolutionState":
                return _Query(state)
            return _Query(app)

    monkeypatch.setattr(
        "internal.extension.database_extension.db",
        SimpleNamespace(session=_Session()),
    )
    monkeypatch.setattr(
        "internal.service.task_episode_service.normalize_task_signature",
        lambda _query: "sig",
    )
    monkeypatch.setattr(
        "internal.service.agent_evolution_matcher.AgentEvolutionMatcher.match",
        classmethod(lambda _cls, _query: state),
    )
    monkeypatch.setattr(
        "internal.service.conductor_service.resolve_valid_agent_pools",
        lambda: {"general"},
    )

    plan = _service()._evolved_app_plan("帮我对比三款滤杯")

    assert plan is not None
    assert plan.execution_mode == ConductorMode.MULTI_AGENT_PARALLEL.value
    assert plan.agents[0].agent_id == str(app_id)
    assert plan.agents[0].model_tier == "2"


def test_multi_agent_policy_collapses_plan_when_disallowed():
    service = _service()
    plan = ConductorPlan(
        execution_mode=ConductorMode.MULTI_AGENT_PARALLEL.value,
        intent="analysis",
        complexity="complex",
        reason="需要并行",
        agents=[
            ConductorAgentTask(task_id="t1", title="A", description="任务A", model_tier="2"),
            ConductorAgentTask(task_id="t2", title="B", description="任务B", model_tier="3"),
        ],
        aggregation_strategy="summarize",
    )

    collapsed = service._apply_multi_agent_policy(plan, False, "分析市场并写报告")

    assert collapsed.execution_mode == ConductorMode.SINGLE_AGENT.value
    assert len(collapsed.agents) == 1
    assert collapsed.agents[0].description == "分析市场并写报告"
    assert collapsed.agents[0].model_tier == "3"
    assert "multi_agent_disabled" in collapsed.reason

    assert service._apply_multi_agent_policy(plan, True) is plan


# ── 时效性查询：不允许退化成直答 ──────────────────────────────


def test_plan_for_time_sensitive_query_short_circuits_llm(monkeypatch):
    """“今天的新闻”必须确定性派单，不能交给 LLM 决定是否检索。"""
    service = _service()
    called = {"invoke": False}

    def _fail_invoke(**_kwargs):
        called["invoke"] = True
        raise AssertionError("时效性查询不应再调用指挥官 LLM 决定直答")

    service._invoke_llm = _fail_invoke
    monkeypatch.setattr(
        "internal.service.conductor_service.resolve_valid_agent_pools",
        lambda: {"general", "research"},
    )

    plan = service.plan("今天的新闻")

    assert called["invoke"] is False
    assert plan.execution_mode == ConductorMode.SINGLE_AGENT.value
    assert len(plan.agents) == 1
    assert plan.agents[0].description == "今天的新闻"
    assert "web_search" in plan.agents[0].required_capabilities
    assert "时效" in plan.reason


def test_fallback_plan_keeps_time_sensitive_query_as_tool_agent(monkeypatch):
    """Conductor 校验/调用失败时，时效查询也不能退化成直答。"""
    monkeypatch.setattr(
        "internal.service.conductor_service.resolve_valid_agent_pools",
        lambda: {"general"},
    )

    live = ConductorService._fallback_plan("今天的新闻", "model down")
    normal = ConductorService._fallback_plan("什么是 RPC", "model down")

    assert live.execution_mode == ConductorMode.SINGLE_AGENT.value
    assert live.agents[0].agent_pool == "general"
    assert normal.execution_mode == ConductorMode.DIRECT_ANSWER.value


def test_conductor_user_context_includes_current_time(monkeypatch):
    from internal.service import conductor_service as conductor_mod

    monkeypatch.setattr(
        "internal.core.agent.business_time.build_current_time_context",
        lambda: "## 当前时间\\n- 当前时间：2026-10-30 18:00:00 CST（周五）",
    )

    section = conductor_mod._build_user_context_section("今天的新闻")

    assert "2026-10-30" in section
    assert "当前时间" in section
