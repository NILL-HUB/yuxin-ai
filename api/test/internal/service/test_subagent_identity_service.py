"""子代理执行身份：App → 角色/模型，以及角色段组合规则。"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.subagent_identity_service import (
    SubAgentIdentity,
    SubAgentIdentityService,
    build_role_section,
)


class _QueryStub:
    def __init__(self, first_result=None):
        self._first = first_result

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._first


class _SessionStub:
    def __init__(self, results):
        self._results = list(results)

    def query(self, *_model):
        return _QueryStub(self._results.pop(0))


def _service(results):
    return SubAgentIdentityService(SimpleNamespace(session=_SessionStub(results)))


def _app(**kwargs):
    defaults = {
        "id": uuid4(),
        "name": "报表助手",
        "description": "负责导出与整理报表",
        "status": "published",
        "is_public": True,
        "app_config_id": uuid4(),
        "normalized_agent_metadata": {
            "enabled": True,
            "capabilities": ["data_analysis", "report"],
            "model_id": "model-x",
            "model_tier": "2",
        },
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_resolve_returns_identity_with_preset_prompt_and_model():
    app = _app()
    config = SimpleNamespace(preset_prompt="你是资深报表分析师")
    identity = _service([app, config]).resolve(str(app.id))

    assert identity is not None
    assert identity.app_id == str(app.id)
    assert identity.name == "报表助手"
    assert identity.system_prompt == "你是资深报表分析师"
    assert identity.capabilities == ["data_analysis", "report"]
    assert identity.model_id == "model-x"
    assert identity.model_tier == "2"


def test_resolve_returns_none_when_app_missing():
    identity = _service([None]).resolve(str(uuid4()))
    assert identity is None


def test_resolve_returns_none_when_agent_disabled():
    app = _app(normalized_agent_metadata={"enabled": False})
    identity = _service([app]).resolve(str(app.id))
    assert identity is None


def test_resolve_works_without_app_config():
    app = _app(app_config_id=None)
    identity = _service([app]).resolve(str(app.id))

    assert identity is not None
    assert identity.system_prompt == ""


def test_resolve_empty_id_returns_none():
    assert _service([]).resolve("") is None


# ── 角色段组合 ───────────────────────────────────────────────────


def _identity(**kwargs):
    defaults = {
        "app_id": "app-1",
        "name": "报表助手",
        "description": "负责导出与整理报表",
        "system_prompt": "你是资深报表分析师",
        "capabilities": ["data_analysis"],
        "model_id": "",
        "model_tier": "",
    }
    defaults.update(kwargs)
    return SubAgentIdentity(**defaults)


def test_role_section_contains_role_task_and_expected_output():
    section = build_role_section(
        _identity(),
        task_description="导出上月销售报表",
        expected_output="xlsx 文件",
    )

    assert "# 你当前的角色" in section
    assert "报表助手" in section
    assert "data_analysis" in section
    assert "你是资深报表分析师" in section
    assert "# 本次子任务" in section
    assert "导出上月销售报表" in section
    assert "期望输出：xlsx 文件" in section
    assert "不要扩大范围" in section


def test_role_section_degrades_without_optional_fields():
    section = build_role_section(_identity(description="", system_prompt="", capabilities=[]))

    assert "报表助手" in section
    assert "# 本次子任务" in section


# ── 组合能力：按 AppConfig 构建 runtime_tools ─────────────────────


class _AppConfigServiceStub:
    def __init__(self, config):
        self.config = config
        self.calls = []

    def get_app_config(self, _app, persist_changes=True):
        self.calls.append(persist_changes)
        return self.config


def test_resolve_builds_runtime_tools_with_full_config_surface(monkeypatch):
    """子代理与主应用同源：MCP/技能/子应用绑定全部随身份下发，不再截断。"""
    app = _app()
    config = {
        "preset_prompt": "你是报表专家",
        "tools": [{"type": "builtin_tool"}],
        "workflows": [{"id": "w1"}],
        "knowledge_base_ids": ["kb1"],
        "mcp_bindings": [{"name": "m"}],
        "mcp_tool_snapshots": [{"name": "s"}],
        "skills": [{"skill_id": "s1"}],
        "agent_bindings": [{"app_id": "a1"}],
    }
    stub = _AppConfigServiceStub(config)
    captured = {}
    runtime_service = SimpleNamespace(runtime_tool_governance_gate="governance-gate")

    def _build(**kwargs):
        captured.update(kwargs)
        return ["tool-a"]

    monkeypatch.setattr(
        "internal.service.app_runtime_service.AppRuntimeService.build_runtime_tools_for_config",
        staticmethod(_build),
    )
    monkeypatch.setattr(
        SubAgentIdentityService,
        "_resolve_composition_services",
        staticmethod(lambda: (runtime_service, "skill-service")),
    )

    identity = _service([app, SimpleNamespace(preset_prompt="你是报表专家")]).resolve(
        str(app.id),
        account=SimpleNamespace(id=uuid4()),
        app_config_service=stub,
        retrieval_service=object(),
    )

    assert identity is not None
    assert identity.runtime_tools == ["tool-a"]
    # 解析身份不能有写库副作用
    assert stub.calls == [False]
    passed = captured["draft_app_config"]
    assert passed is config
    assert captured["skill_service"] == "skill-service"
    assert captured["app_service"] is runtime_service
    # 治理门不得因为走子代理被绕过
    assert captured["governance_gate"] == "governance-gate"
    assert captured["runtime_context"]["root_app_id"] == str(app.id)


def test_resolve_skips_tool_build_without_dependencies():
    app = _app(app_config_id=None)
    identity = _service([app]).resolve(str(app.id))

    assert identity is not None
    assert identity.runtime_tools == []


def test_resolve_degrades_when_tool_build_raises(monkeypatch):
    app = _app()
    stub = _AppConfigServiceStub({})

    def _boom(**_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "internal.service.app_runtime_service.AppRuntimeService.build_runtime_tools_for_config",
        staticmethod(_boom),
    )

    identity = _service([app, SimpleNamespace(preset_prompt="你是报表专家")]).resolve(
        str(app.id),
        account=SimpleNamespace(id=uuid4()),
        app_config_service=stub,
        retrieval_service=object(),
    )

    assert identity is not None
    assert identity.runtime_tools == []
    assert identity.name == "报表助手"
