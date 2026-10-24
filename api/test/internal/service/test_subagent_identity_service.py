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
