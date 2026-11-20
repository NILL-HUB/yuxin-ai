"""系统提示词库：custom/YAML 双源可见性（yaml_outdated）纯逻辑用例。"""
from datetime import datetime
from types import SimpleNamespace

from internal.service.system_prompt_library_service import SystemPromptLibraryService


def _seg(content: str):
    now = datetime(2026, 11, 21, 6, 0, 0)
    return SimpleNamespace(
        content=content,
        enabled=True,
        updated_at=now,
        created_at=now,
        metadata_={},
    )


def _doc(source: str):
    return SimpleNamespace(id="doc-1", metadata_={"source": source, "content_hash": "h"})


def test_yaml_outdated_true_when_custom_differs_from_yaml():
    """custom 版本与 YAML 默认值不同 → 必须可被管理端识别（否则改进静默不生效）。"""
    svc = SystemPromptLibraryService()
    item = svc._build_managed_item(
        "agent_system_prompt_template",
        "NEW YAML BODY（含事实底线）",
        base=object(),
        yaml_meta={"name": "智能体身份模板", "description": "d"},
        doc=_doc("custom"),
        seg=_seg("OLD CUSTOM BODY"),
        detail=True,
    )
    assert item["source"] == "custom"
    assert item["yaml_outdated"] is True


def test_yaml_outdated_false_when_custom_matches_yaml():
    svc = SystemPromptLibraryService()
    body = "SAME BODY"
    item = svc._build_managed_item(
        "k",
        body,
        base=object(),
        yaml_meta={"name": "n", "description": "d"},
        doc=_doc("custom"),
        seg=_seg(body),
        detail=True,
    )
    assert item["yaml_outdated"] is False


def test_yaml_outdated_false_for_catalog_source():
    svc = SystemPromptLibraryService()
    item = svc._build_managed_item(
        "k",
        "YAML BODY",
        base=object(),
        yaml_meta={"name": "n", "description": "d"},
        doc=_doc("catalog"),
        seg=_seg("YAML BODY"),
        detail=True,
    )
    assert item["source"] == "catalog"
    assert item["yaml_outdated"] is False
