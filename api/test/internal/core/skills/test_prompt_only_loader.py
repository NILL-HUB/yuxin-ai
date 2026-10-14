"""prompt-only 技能指引加载器测试。

覆盖：正文提取单一实现、加载器构造（名字前缀 / 描述 / 空正文返回 None）、
返回结构与 FunctionCallAgent 消费端契约一致（prompt / lease_id / 身份键字段）。
"""

from internal.core.skills import (
    PROMPT_ONLY_SKILL_LOADER_PREFIX,
    build_prompt_only_loader_tool,
    extract_skill_readme,
)
from internal.core.skills.prompt_only_loader import MAX_LOADED_README_CHARS


def test_extract_skill_readme_prefers_bundle_then_fallbacks():
    assert (
        extract_skill_readme(
            bundle={"skill.md": "  正文 A  "},
            manifest={"readme": "正文 B"},
            package_readme="正文 C",
            fallback_description="描述 D",
        )
        == "正文 A"
    )
    assert (
        extract_skill_readme(
            bundle={},
            manifest={"readme": "正文 B"},
            package_readme="正文 C",
            fallback_description="描述 D",
        )
        == "正文 C"
    )
    assert (
        extract_skill_readme(
            bundle=None,
            manifest={"readme": "正文 B"},
            package_readme="",
            fallback_description="描述 D",
        )
        == "正文 B"
    )
    assert (
        extract_skill_readme(
            bundle=None,
            manifest=None,
            package_readme="",
            fallback_description="描述 D",
        )
        == "描述 D"
    )


def test_build_prompt_only_loader_tool_name_and_contract():
    tool = build_prompt_only_loader_tool(
        skill_id="skill-uuid-1",
        source_key="migrate-to-codex",
        name="migrate-to-codex",
        label="迁移到 Codex",
        description="把项目迁移到 Codex 配置",
        category="开发",
        readme="# 指引\n第一步……",
    )
    assert tool is not None
    assert tool.name == f"{PROMPT_ONLY_SKILL_LOADER_PREFIX}migrate-to-codex"
    assert "指引" in tool.description

    result = tool.invoke({})
    assert isinstance(result, dict)
    assert result["prompt"] == "# 指引\n第一步……"
    assert result["source_key"] == "migrate-to-codex"
    assert result["skill_id"] == "skill-uuid-1"
    assert result["executor_type"] == "prompt"
    assert result["loaded"] is True
    assert result["ephemeral"] is True
    assert result["lease_id"]


def test_build_prompt_only_loader_tool_normalizes_source_key():
    tool = build_prompt_only_loader_tool(
        skill_id="id-1",
        source_key="weird.key/name",
        name="x",
        label="X",
        description="",
        category="",
        readme="正文",
    )
    assert tool is not None
    assert tool.name == f"{PROMPT_ONLY_SKILL_LOADER_PREFIX}weird_key_name"


def test_build_prompt_only_loader_tool_returns_none_without_readme():
    assert (
        build_prompt_only_loader_tool(
            skill_id="id-1",
            source_key="key",
            name="x",
            label="X",
            description="",
            category="",
            readme="   ",
        )
        is None
    )


def test_build_prompt_only_loader_tool_clips_oversized_readme():
    # 技能正文实测最大 ~10 万字符：不限长会让单次注入撑爆小窗口模型
    long_readme = "前" * 30000 + "尾" * 10000
    tool = build_prompt_only_loader_tool(
        skill_id="id-1",
        source_key="big-skill",
        name="big",
        label="大技能",
        description="",
        category="",
        readme=long_readme,
    )
    assert tool is not None
    result = tool.invoke({})
    assert "已截断" in result["prompt"]
    assert f"原长度 {len(long_readme)} 字符" in result["prompt"]
    assert len(result["prompt"]) <= MAX_LOADED_README_CHARS + 100
