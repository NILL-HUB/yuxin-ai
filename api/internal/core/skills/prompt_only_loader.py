"""prompt-only 技能的「指引加载器」工具构造 + 技能正文提取（单一权威）。

**背景**：prompt-only 技能（``executor_type=prompt``）没有可执行体，正文
（skill.md）是给模型的指引。历史缺陷（2026-10-14 上下文防爆审计）：这类技能
既没有执行工具（``SkillToolFactory`` 只展开 scf），也没有任何加载入口，正文在
对话链路完全不可达；而 Agent 侧（``FunctionCallAgent._tools_node``）早已实现
「加载器结果 → 当轮注入 → 身份去重 → 租约回收」的完整**消费端**，唯独缺
生产端的加载器工具。

本模块补齐生产端：把技能正文包成 ``skill_prompt__{source_key}`` 工具（轻量
描述、无参数），模型调用后正文按需注入当前轮次（不常驻上下文，标记为
ephemeral）。与 ``SkillToolFactory``（scf 执行体）是两条按 ``executor_type``
分流的并列路径。
"""
from __future__ import annotations

import re
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

# 加载器工具名前缀（消费端 FunctionCallAgent 按此前缀识别，勿改）
PROMPT_ONLY_SKILL_LOADER_PREFIX = "skill_prompt__"

# OpenAI function name 规范：仅 [a-zA-Z0-9_-]；前缀 14 字符 + 段 48 字符 ≤ 64
_INVALID_NAME_CHARS = re.compile(r"[^a-zA-Z0-9_-]")
_MAX_NAME_SEGMENT = 48
# 加载器描述里引用的技能用途摘要上限（避免长描述顶掉工具预算）
_MAX_DESCRIPTION_CHARS = 120

# 正文注入上限：技能正文实测最大 10 万字符（平均 6.3k）——不设上限时单个技能
# 注入即可撑爆小窗口模型。超出按「头 70% + 尾 30%」截断并注明原始长度
# （与工具结果截断/技能附录预算同一口径）。
MAX_LOADED_README_CHARS = 8000


def _clip_readme(readme: str, max_chars: int) -> str:
    if max_chars <= 0 or len(readme) <= max_chars:
        return readme
    head_size = int(max_chars * 0.7)
    tail_size = max_chars - head_size
    marker = f"\n...[技能正文过长，已截断，原长度 {len(readme)} 字符]...\n"
    return f"{readme[:head_size]}{marker}{readme[-tail_size:]}"


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def extract_skill_readme(
    *,
    bundle: Any,
    manifest: Any,
    package_readme: str = "",
    fallback_description: str = "",
) -> str:
    """从技能包各来源提取正文（skill.md/README.md → package.readme → manifest → 描述）。

    唯一实现：``SkillService._extract_skill_readme`` 与 prompt-only 加载器共用，
    避免两条路径各写一套提取口径。
    """
    if isinstance(bundle, dict):
        for key in ("skill.md", "README.md", "readme.md"):
            readme = _normalize_text(bundle.get(key))
            if readme:
                return readme
    readme = _normalize_text(package_readme)
    if readme:
        return readme
    if isinstance(manifest, dict):
        readme = _normalize_text(manifest.get("readme"))
        if readme:
            return readme
    return _normalize_text(fallback_description)


def build_prompt_only_loader_tool(
    *,
    skill_id: str,
    source_key: str,
    name: str,
    label: str,
    description: str,
    category: str,
    readme: str,
) -> BaseTool | None:
    """构造 prompt-only 技能的指引加载器工具；正文为空时返回 None。"""
    prompt_text = _normalize_text(readme)
    if not prompt_text:
        return None

    normalized_source_key = _normalize_text(source_key) or _normalize_text(skill_id)
    name_segment = _INVALID_NAME_CHARS.sub("_", normalized_source_key)[:_MAX_NAME_SEGMENT]
    if not name_segment:
        return None
    tool_name = f"{PROMPT_ONLY_SKILL_LOADER_PREFIX}{name_segment}"

    skill_label = _normalize_text(label) or _normalize_text(name) or normalized_source_key
    purpose = _normalize_text(description)[:_MAX_DESCRIPTION_CHARS]
    description_text = (
        f"{skill_label}（技能指引）：调用后在本轮获得该技能的完整使用指引。"
        f"仅在任务与技能用途匹配时调用；指引仅当前轮有效，不会长期保留。"
    )
    if purpose:
        description_text = f"{description_text}技能用途：{purpose}"

    payload = {
        "skill_id": _normalize_text(skill_id),
        "source_key": normalized_source_key,
        "name": _normalize_text(name),
        "label": skill_label,
        "description": _normalize_text(description),
        "category": _normalize_text(category),
        "executor_type": "prompt",
        "prompt": _clip_readme(prompt_text, MAX_LOADED_README_CHARS),
        "ephemeral": True,
        "loaded": True,
    }

    def tool_func() -> dict:
        from uuid import uuid4

        # lease_id 供消费端回收日志/审计定位本次注入（每次加载独立租约）
        return {**payload, "lease_id": str(uuid4())}

    return StructuredTool.from_function(
        func=tool_func,
        name=tool_name,
        description=description_text,
        # 用户面进度用展示名（否则进度卡只显示泛化的「工具」）
        metadata={"display_label": f"加载技能：{skill_label}"},
    )
