"""PromptPolicy 运行时消费（单一权威）。

`ConversationProfile.prompt_policy` 声明入口可用的提示词层；本模块把这份政策
真正应用起来，避免各 service 各自拼人格/记忆提示词：

- `PromptPolicy.USER_PERSONA`（仅 `assistant_agent`）：
  1. 小钰身份与人格（系统知识库「身份认知」原文，最高优先级）
  2. 小钰表达纪律（`user_persona_expression_guidance`，主回答与进度旁白统一）
  3. 记忆的自然表达（`memory_expression_guidance`）
- 其它 policy（APP_PRESET / APP_DRAFT_PRESET / PROMPT_COMPARE / ADMIN_TOOL_PROMPT）
  一律不注入用户人格与记忆表达层，保持应用/调试/管理端中性。

提示词正文统一走 `SystemPromptLibraryService`（DB 可管理 > YAML 兜底）；
本模块只负责「按入口政策选择并组织哪些层」。
"""

from __future__ import annotations

from internal.core.agent.conversation_profiles import (
    PromptPolicy,
    require_conversation_profile,
)

USER_PERSONA_EXPRESSION_PROMPT_KEY = "user_persona_expression_guidance"
MEMORY_EXPRESSION_PROMPT_KEY = "memory_expression_guidance"
NARRATOR_TASK_PROMPT_KEY = "thought_summary_system_prompt"

PERSONA_IDENTITY_HEADING = "## 小钰身份与人格（最高优先级；用户可见回复必须遵守）"
PERSONA_EXPRESSION_HEADING = "## 小钰表达纪律（主回答与进度旁白统一）"
MEMORY_EXPRESSION_HEADING = "## 记忆的自然表达"


def _load_policy_prompt(prompt_key: str) -> str:
    """按系统提示词库规则读取策略层提示词（DB > YAML 兜底）；失败返回空串。"""
    try:
        from internal.service.system_prompt_library_service import (
            SystemPromptLibraryService,
        )

        return str(
            SystemPromptLibraryService().get_prompt_or_default(prompt_key) or ""
        ).strip()
    except Exception:
        return ""


def _allows_user_persona(entry_kind: str) -> bool:
    profile = require_conversation_profile(entry_kind)
    return bool(
        profile.allows_user_persona
        and profile.prompt_policy is PromptPolicy.USER_PERSONA
    )


def persona_prompt_layers(
    entry_kind: str,
    *,
    system_knowledge: str = "",
    expression_prompt: str | None = None,
    memory_guidance: str | None = None,
) -> list[tuple[str, str]]:
    """按入口 prompt_policy 返回用户端人格层（heading, content）；非用户入口为空。"""
    if not _allows_user_persona(entry_kind):
        return []

    layers: list[tuple[str, str]] = []
    knowledge = str(system_knowledge or "").strip()
    if knowledge:
        layers.append((PERSONA_IDENTITY_HEADING, knowledge))

    expression = (
        _load_policy_prompt(USER_PERSONA_EXPRESSION_PROMPT_KEY)
        if expression_prompt is None
        else str(expression_prompt or "").strip()
    )
    if expression:
        layers.append((PERSONA_EXPRESSION_HEADING, expression))

    memory = memory_expression_guidance(
        entry_kind, memory_prompt=memory_guidance
    )
    if memory:
        layers.append((MEMORY_EXPRESSION_HEADING, memory))
    return layers


def memory_expression_guidance(
    entry_kind: str, *, memory_prompt: str | None = None
) -> str:
    """用户端记忆自然表达规范；非用户入口返回空串。"""
    if not _allows_user_persona(entry_kind):
        return ""
    if memory_prompt is not None:
        return str(memory_prompt or "").strip()
    return _load_policy_prompt(MEMORY_EXPRESSION_PROMPT_KEY)


def persona_system_prompt(
    entry_kind: str,
    *,
    task_prompt: str = "",
    include_memory_guidance: bool = False,
    expression_prompt: str | None = None,
    system_knowledge: str = "",
) -> str:
    """把 PromptPolicy 人格层与任务提示词组合（仅用户端入口附加人格层）。

    用于进度旁白、首页开场介绍等独立 system prompt：模式相同的用户端入口
    共享表达纪律，其它入口只保留任务提示词。``include_memory_guidance=False``
    时跳过记忆表达层（如一次性的开场介绍无需记忆块指导）。
    """
    base = str(task_prompt or "").strip()
    if not base:
        return ""
    if not _allows_user_persona(entry_kind):
        return base
    layers = persona_prompt_layers(
        entry_kind,
        system_knowledge=system_knowledge,
        expression_prompt=expression_prompt,
        memory_guidance=None if include_memory_guidance else "",
    )
    sections = [
        f"{heading}\n{content}".strip()
        for heading, content in layers
        if str(content or "").strip()
    ]
    sections.append(base)
    return "\n\n".join(sections)


def narrator_system_prompt(
    entry_kind: str,
    *,
    task_prompt: str = "",
    expression_prompt: str | None = None,
) -> str:
    """进度旁白系统提示词：用户端共享人格表达层，其它入口只保留中性任务说明。"""
    base = str(task_prompt or "").strip()
    if not base:
        base = _load_policy_prompt(NARRATOR_TASK_PROMPT_KEY)
    return persona_system_prompt(
        entry_kind,
        task_prompt=base,
        include_memory_guidance=False,
        expression_prompt=expression_prompt,
    )
