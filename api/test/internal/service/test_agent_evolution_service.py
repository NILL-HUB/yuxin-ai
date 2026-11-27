"""垂直 App 自进化：检测、草稿校验与补丁生成。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.agent_evolution_service import (
    AgentEvolutionService,
    RepeatedTaskCluster,
)


def _service():
    service = AgentEvolutionService.__new__(AgentEvolutionService)
    service.db = MagicMock()
    service.create = MagicMock(side_effect=lambda model, **kw: SimpleNamespace(**kw))
    service.update = MagicMock()
    return service


def _cluster(signature="生成每日运营简报并发送站内信", category="data"):
    return RepeatedTaskCluster(
        signature=signature, category=category, count=4, resolved=3, failed=1, tool_calls=8
    )


def test_trivial_signatures_are_filtered():
    service = _service()

    assert service._is_meaningful("hi") is False
    assert service._is_meaningful("你好") is False
    assert service._is_meaningful("生成每日运营简报") is True


def test_pool_inference_by_category_and_keywords():
    service = _service()

    assert service._pool_for(_cluster(category="", signature="修复代码 bug")) == "coding"
    assert service._pool_for(_cluster(category="", signature="分析销售数据报表")) == "data"
    assert service._pool_for(_cluster(category="", signature="写一份周报文档")) == "office"
    assert service._pool_for(_cluster(category="", signature="随意聊聊")) == "general"


def test_heuristic_tools_match_keywords():
    service = _service()
    catalog = [
        {
            "id": "office:export_document",
            "provider": "office",
            "name": "export_document",
            "label": "导出文档",
            "description": "把内容导出为 Word/PDF",
            "keywords": ["文档", "周报", "导出"],
        },
        {
            "id": "search:web_search",
            "provider": "search",
            "name": "web_search",
            "label": "网页搜索",
            "description": "联网检索",
            "keywords": ["搜索", "新闻"],
        },
    ]

    matched = service._heuristic_tools(_cluster(signature="写一份周报文档"), catalog)

    assert [item["id"] for item in matched] == ["office:export_document"]


def test_validate_draft_drops_unknown_tools_and_kb():
    service = _service()
    service._default_model_config = MagicMock(return_value={})
    catalog = [
        {
            "id": "office:export_document",
            "provider": "office",
            "name": "export_document",
            "label": "导出文档",
            "description": "",
            "keywords": ["文档"],
        }
    ]
    kbs = [{"id": "kb-1", "name": "平台知识库", "description": ""}]

    draft = service._validate_draft(
        {
            "name": "周报助手",
            "preset_prompt": "你是周报助手，负责把要点整理成结构化周报并输出表格。",
            "tools": ["office:export_document", "unknown:tool"],
            "knowledge_base_ids": ["kb-1", "kb-x"],
            "capabilities": ["周报"],
            "task_types": ["report"],
            "primary_pool": "office",
            "model_tier": "2",
        },
        _cluster(),
        catalog,
        kbs,
    )

    assert draft is not None
    assert [item["tool_id"] for item in draft["tools"]] == ["export_document"]
    assert draft["knowledge_base_ids"] == ["kb-1"]
    assert draft["agent_metadata"]["evolution_managed"] is True


def test_validate_draft_rejects_too_short_prompt():
    service = _service()
    service._default_model_config = MagicMock(return_value={})

    assert (
        service._validate_draft(
            {"name": "x", "preset_prompt": "太短"}, _cluster(), [], []
        )
        is None
    )


def test_build_patch_only_returns_changed_fields(monkeypatch):
    service = _service()
    app = SimpleNamespace(
        id="app-1",
        account_id=None,
        normalized_agent_metadata={
            "capabilities": ["旧能力"],
            "task_types": ["old"],
            "primary_pool": "general",
            "model_tier": "2",
        },
    )
    current = {
        "preset_prompt": "旧提示词",
        "tools": [
            {"type": "builtin_tool", "provider_id": "office", "tool_id": "export_document"}
        ],
        "knowledge_base_ids": [],
        "model_config": {},
    }

    class _ConfigService:
        def __init__(self, *args, **kwargs):
            pass

        def get_draft_app_config(self, *_args, **_kwargs):
            return current

    draft = {
        "preset_prompt": "新的提示词，包含职责与输出格式要求。",
        "tools": [
            {"type": "builtin_tool", "provider_id": "office", "tool_id": "export_document"},
            {"type": "builtin_tool", "provider_id": "search", "tool_id": "web_search"},
        ],
        "knowledge_base_ids": ["kb-1"],
        "model_config": {"provider": "p", "model": "m", "parameters": {}},
        "agent_metadata": {
            "capabilities": ["周报"],
            "task_types": ["report"],
            "primary_pool": "office",
            "model_tier": "3",
        },
    }

    patch = service._build_patch(app, draft, config_service=_ConfigService())

    assert patch["preset_prompt"].startswith("新的提示词")
    assert len(patch["tools"]) == 2
    assert patch["knowledge_base_ids"] == ["kb-1"]
    assert patch["model_config"]["model"] == "m"
    assert patch["agent_metadata"]["primary_pool"] == "office"
    assert patch["agent_metadata"]["model_tier"] == "3"


def test_canonical_tools_sorted_ids():
    assert AgentEvolutionService._canonical_tools(
        [
            {"provider_id": "b", "tool_id": "2"},
            {"provider_id": "a", "tool_id": "1"},
        ]
    ) == ["a:1", "b:2"]


def test_validate_draft_carries_skill_provenance():
    service = _service()
    service._default_model_config = MagicMock(return_value={})
    evidence = {
        "skill_id": "skill-weekly",
        "name": "运营周报",
        "template": "先收集数据，再按固定结构输出",
    }

    draft = service._validate_draft(
        {
            "name": "周报助手",
            "preset_prompt": "你是周报助手，负责整理运营数据并输出结构化周报。",
            "tools": [],
            "knowledge_base_ids": [],
            "capabilities": ["周报"],
            "task_types": ["report"],
            "primary_pool": "office",
            "model_tier": "2",
        },
        _cluster(),
        [],
        [],
        skill_evidence=evidence,
    )

    assert draft is not None
    assert draft["agent_metadata"]["source_skill_ids"] == ["skill-weekly"]
    assert draft["skill_refs"] == [evidence]


def test_fallback_draft_embeds_skill_template():
    service = _service()
    service._default_model_config = MagicMock(return_value={})
    evidence = {
        "skill_id": "skill-weekly",
        "name": "运营周报",
        "template": "步骤一：收集数据\n步骤二：输出周报",
    }

    draft = service._fallback_draft(_cluster(), [], skill_evidence=evidence)

    assert draft is not None
    assert "已验证流程" in draft["preset_prompt"]
    assert "步骤一：收集数据" in draft["preset_prompt"]
    assert draft["agent_metadata"]["source_skill_ids"] == ["skill-weekly"]


def test_skill_evidence_reads_active_skill_by_signature(monkeypatch):
    from internal.service.memory.skill_emergence import Skill, SkillEmergence

    skill = Skill(
        skill_id="skill-weekly",
        name="运营周报",
        template="先收集数据",
        source_signature="sig-weekly",
        status="active",
    )
    monkeypatch.setattr(
        SkillEmergence,
        "find_active_skill_by_signature",
        lambda self, owner_key, signature: skill,
    )
    service = _service()

    from uuid import uuid4

    evidence = service._skill_evidence(uuid4(), "sig-weekly")

    assert evidence is not None
    assert evidence["skill_id"] == "skill-weekly"
    assert evidence["template"] == "先收集数据"


def test_agent_metadata_preserves_source_skill_ids():
    from internal.entity.agent_entity import normalize_agent_metadata

    metadata = normalize_agent_metadata(
        {"source_skill_ids": ["skill-a", "skill-b"], "evolution_managed": True}
    )

    assert metadata["source_skill_ids"] == ["skill-a", "skill-b"]
    assert metadata["evolution_managed"] is True
