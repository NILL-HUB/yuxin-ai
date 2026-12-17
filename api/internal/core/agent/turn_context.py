"""本轮动态上下文（TurnContext）的统一契约与装配。

缓存命中要求「system + history」构成稳定前缀。记忆召回、用户目标、待办/日程、
后台任务、主动动态与当前时间每轮都会变，一旦写进 system 就会让其后所有历史消息
落在变化前缀之后，provider 的前缀缓存永远无法跨轮命中。因此这些动态内容统一由
本模块组织成 `TurnContext`，并拼到**当前用户消息**里（`prepend_turn_context`）。

单一权威：
- `TurnContext.build()`：按 `ConversationProfile.memory_scope` 过滤各 section，
  统一顺序为 长期记忆 → 用户长期记忆 → 用户长期目标 → 未完成事项 → 临近日程
  → 后台任务 → 小钰动态 → 工作台进展 → 当前时间；
- `TurnContext.render()`：唯一渲染口径（标签块 + 当前时间区段）；
- `TurnContext.trace()` / `ledger()`：可观测元数据（kind/tag/source/chars，不含正文，
  避免日志泄漏 PII）；`dropped` 记录被过滤/丢弃的来源与原因。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from internal.core.agent.business_time import build_current_time_context
from internal.core.agent.conversation_profiles import (
    MemoryScope,
    require_conversation_profile,
)

logger = logging.getLogger(__name__)

_SECTION_TAGS = (
    "长期记忆",
    "用户长期记忆",
    "用户长期目标",
    "未完成事项",
    "临近日程",
    "后台任务",
    "小钰动态",
    "工作台进展",
)
_MEMORY_TAGS = "|".join(_SECTION_TAGS)
_EMPTY_MEMORY_BLOCK_PATTERN = re.compile(rf"\n?<({_MEMORY_TAGS})>\s*</\1>\n?")
_MEMORY_BLOCK_PATTERN = re.compile(rf"<({_MEMORY_TAGS})>.*?</\1>", re.DOTALL)
_CURRENT_TIME_HEADER = "## 当前时间（重要）"
_TRUNCATION_MARKER = "…"


@dataclass(frozen=True)
class _SectionSpec:
    tag: str
    scopes: frozenset[MemoryScope]
    order: int
    default_source: str = ""


_MEMORY_SCOPES = frozenset(
    {
        MemoryScope.USER_ACCOUNT,
        MemoryScope.APP_OWNER_OR_CALLER,
        MemoryScope.DEBUG_RECALL,
    }
)
_USER_SCOPES = frozenset({MemoryScope.USER_ACCOUNT})
_ALL_SCOPES = frozenset(MemoryScope)

_SECTION_SPECS: dict[str, _SectionSpec] = {
    "long_term_memory": _SectionSpec("长期记忆", _MEMORY_SCOPES, 10, "distant_summary"),
    "user_memory": _SectionSpec("用户长期记忆", _MEMORY_SCOPES, 20, "user_memory_recall"),
    "user_goals": _SectionSpec("用户长期目标", _USER_SCOPES, 30, "user_goal_service"),
    "work_items": _SectionSpec("未完成事项", _USER_SCOPES, 40, "work_item_service"),
    "schedules": _SectionSpec("临近日程", _USER_SCOPES, 50, "schedule_task_service"),
    "background_tasks": _SectionSpec("后台任务", _USER_SCOPES, 60, "task_session_service"),
    "proactive_feed": _SectionSpec("小钰动态", _USER_SCOPES, 70, "proactive_feed_service"),
    "workbench": _SectionSpec("工作台进展", _USER_SCOPES, 80, "video_draft_service"),
    "current_time": _SectionSpec("", _ALL_SCOPES, 999, "business_time"),
}

# 供配置/测试/来源服务使用的公开常量（标签与允许 scope 仍以本模块为唯一权威）。
TURN_CONTEXT_SOURCE_KINDS = (
    "work_items",
    "schedules",
    "background_tasks",
    "proactive_feed",
    "workbench",
)
TURN_CONTEXT_SECTION_TAGS: dict[str, str] = {
    kind: spec.tag for kind, spec in _SECTION_SPECS.items() if spec.tag
}


@dataclass(frozen=True)
class TurnContextSection:
    """已通过入口策略过滤的动态上下文 section。"""

    kind: str
    tag: str
    text: str
    source: str
    max_chars: int = 0
    truncated: bool = False


@dataclass(frozen=True)
class TurnContextDrop:
    """被过滤/预算丢弃的 section 元数据（不含正文）。"""

    kind: str
    tag: str
    source: str
    chars: int
    reason: str


def turn_context_section_payload(
    kind: str,
    *,
    text: str,
    source: str,
    max_chars: int = 0,
    truncated: bool = False,
) -> dict[str, Any]:
    """构造可跨线程/可 JSON 序列化的 section payload（tag 由核心权威补齐）。"""
    spec = _SECTION_SPECS.get(str(kind or ""))
    return {
        "kind": str(kind or ""),
        "tag": spec.tag if spec else "",
        "text": str(text or ""),
        "source": str(source or (spec.default_source if spec else "")),
        "max_chars": max(0, int(max_chars or 0)),
        "truncated": bool(truncated),
    }


def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    if max_chars <= len(_TRUNCATION_MARKER):
        return _TRUNCATION_MARKER[:max_chars], True
    return text[: max_chars - len(_TRUNCATION_MARKER)].rstrip() + _TRUNCATION_MARKER, True


def _coerce_section(value: TurnContextSection | Mapping[str, Any]) -> TurnContextSection | None:
    if isinstance(value, TurnContextSection):
        return value
    if isinstance(value, Mapping):
        return TurnContextSection(
            kind=str(value.get("kind") or ""),
            tag=str(value.get("tag") or ""),
            text=str(value.get("text") or ""),
            source=str(value.get("source") or ""),
            max_chars=max(0, int(value.get("max_chars") or 0)),
            truncated=bool(value.get("truncated") or False),
        )
    return None


def _coerce_drop(value: TurnContextDrop | Mapping[str, Any]) -> TurnContextDrop | None:
    if isinstance(value, TurnContextDrop):
        return value
    if isinstance(value, Mapping):
        return TurnContextDrop(
            kind=str(value.get("kind") or ""),
            tag=str(value.get("tag") or ""),
            source=str(value.get("source") or ""),
            chars=max(0, int(value.get("chars") or 0)),
            reason=str(value.get("reason") or "unknown"),
        )
    return None


@dataclass(frozen=True)
class TurnContext:
    """一轮对话的动态上下文（单一权威模型）。"""

    entry_kind: str
    sections: tuple[TurnContextSection, ...]
    dropped: tuple[TurnContextDrop, ...] = ()

    @classmethod
    def build(
        cls,
        *,
        entry_kind: str = "assistant_agent",
        long_term_memory: str = "",
        user_memory: str = "",
        user_goals: str = "",
        current_time: str | None = None,
        extra_sections: Iterable[TurnContextSection | Mapping[str, Any]] | None = None,
        dropped_sections: Iterable[TurnContextDrop | Mapping[str, Any]] | None = None,
    ) -> "TurnContext":
        profile = require_conversation_profile(entry_kind)
        memory_scope = profile.memory_scope
        dropped: list[TurnContextDrop] = []

        def scope_allowed(kind: str) -> bool:
            spec = _SECTION_SPECS.get(kind)
            return bool(spec and memory_scope in spec.scopes)

        def append_section(
            kind: str,
            text: str,
            source: str,
            *,
            tag: str = "",
            max_chars: int = 0,
            truncated: bool = False,
        ) -> None:
            spec = _SECTION_SPECS.get(kind)
            effective_tag = tag or (spec.tag if spec else "")
            raw_text = str(text or "").strip()
            chars = len(raw_text)
            if not scope_allowed(kind):
                if raw_text:
                    dropped.append(
                        TurnContextDrop(kind, effective_tag, source, chars, "profile_scope")
                    )
                return
            if not raw_text:
                return
            if max_chars > 0:
                clipped, was_truncated = _truncate_text(raw_text, max_chars)
                truncated = truncated or was_truncated
                raw_text = clipped
            if not raw_text:
                return
            sections.append(
                TurnContextSection(
                    kind=kind,
                    tag=effective_tag,
                    text=raw_text,
                    source=source or (spec.default_source if spec else ""),
                    max_chars=max(0, max_chars or 0),
                    truncated=truncated,
                )
            )

        sections: list[TurnContextSection] = []
        # 内置动态上下文（顺序固定，与原有标签/过滤语义保持一致）。
        append_section(
            "long_term_memory",
            long_term_memory,
            "distant_summary",
            tag=_SECTION_SPECS["long_term_memory"].tag,
        )
        append_section(
            "user_memory",
            user_memory,
            "user_memory_recall",
            tag=_SECTION_SPECS["user_memory"].tag,
        )
        append_section(
            "user_goals",
            user_goals,
            "user_goal_service",
            tag=_SECTION_SPECS["user_goals"].tag,
        )

        # 扩展来源（待办/日程/后台任务/主动动态/工作台等）：按 kind 固定顺序输出。
        coerced_extras: list[TurnContextSection] = []
        for raw in extra_sections or ():
            section = _coerce_section(raw)
            if section is None:
                dropped.append(
                    TurnContextDrop("", "", "", 0, "invalid_section")
                )
                continue
            coerced_extras.append(section)
        coerced_extras.sort(
            key=lambda section: (
                _SECTION_SPECS.get(section.kind).order
                if _SECTION_SPECS.get(section.kind)
                else 10_000,
            )
        )
        for section in coerced_extras:
            spec = _SECTION_SPECS.get(section.kind)
            if spec is None or section.kind == "current_time":
                dropped.append(
                    TurnContextDrop(
                        section.kind,
                        section.tag,
                        section.source,
                        len(section.text),
                        "unknown_kind",
                    )
                )
                continue
            append_section(
                section.kind,
                section.text,
                section.source or spec.default_source,
                tag=section.tag or spec.tag,
                max_chars=section.max_chars,
                truncated=section.truncated,
            )

        # 显式丢弃记录（来源服务未满足相关性/预算/异常等）。
        for raw_drop in dropped_sections or ():
            drop = _coerce_drop(raw_drop)
            if drop is not None:
                dropped.append(drop)

        time_text = build_current_time_context() if current_time is None else current_time
        append_section(
            "current_time",
            time_text,
            "business_time",
            tag="",
        )

        context = cls(entry_kind=entry_kind, sections=tuple(sections), dropped=tuple(dropped))
        logger.debug(
            "turn_context built entry_kind=%s sections=%s dropped=%s",
            entry_kind,
            context.trace(),
            context.dropped_trace(),
        )
        return context

    def render(self) -> str:
        parts: list[str] = []
        for section in self.sections:
            text = str(section.text or "").strip()
            if not text:
                continue
            if section.tag:
                parts.append(f"<{section.tag}>\n{text}\n</{section.tag}>")
            else:
                parts.append(text)
        return "\n\n".join(parts)

    def trace(self) -> list[dict[str, Any]]:
        """可观测元数据（不含正文，便于日志/ledger，不泄漏用户内容）。"""
        items: list[dict[str, Any]] = []
        for section in self.sections:
            item: dict[str, Any] = {
                "kind": section.kind,
                "tag": section.tag,
                "source": section.source,
                "chars": len(section.text),
            }
            if section.truncated:
                item["truncated"] = True
            items.append(item)
        return items

    def dropped_trace(self) -> list[dict[str, Any]]:
        return [
            {
                "kind": drop.kind,
                "tag": drop.tag,
                "source": drop.source,
                "chars": drop.chars,
                "reason": drop.reason,
            }
            for drop in self.dropped
        ]

    def ledger(self) -> dict[str, Any]:
        """本轮上下文账本（元数据 + 丢弃原因，不含任何正文）。"""
        return {
            "entry_kind": self.entry_kind,
            "sections": self.trace(),
            "dropped": self.dropped_trace(),
        }


def strip_turn_context(content: str) -> str:
    """从已注入本轮上下文的用户消息中还原原始诉求。

    审批续跑、失败重试等场景需要的是用户真正说的话，而不是每轮都会变的
    「长期记忆 + 用户长期目标 + ... + 当前时间」前缀。历史上直接把整段注入内容当作
    user_query 存进审批记录，续跑时 Agent 会看到一大段记忆摘要，反而回头问用户
    「你要我做什么」（2026-11-04 真实走查复现）。
    """
    text = _MEMORY_BLOCK_PATTERN.sub("", str(content or "")).strip()
    if _CURRENT_TIME_HEADER not in text:
        return text
    before, after = text.split(_CURRENT_TIME_HEADER, 1)
    # 时间区段是紧跟在标题后的第一段（当前时间 + 换算规则），原始诉求在空行之后。
    _, separator, tail = after.partition("\n\n")
    if separator and tail.strip():
        return tail.strip()
    # 没有原始诉求时宁可回退到记忆块之前的内容，也不要返回时间说明。
    return before.strip()


def strip_empty_memory_blocks(system_prompt: str) -> str:
    """删除模板里渲染为空的动态占位块（动态上下文已移到用户消息）。

    只处理已知的动态上下文标签，避免误删管理员自定义的其他空块。
    """
    return _EMPTY_MEMORY_BLOCK_PATTERN.sub("\n", str(system_prompt or "")).strip()


def build_turn_context_model(
    *,
    long_term_memory: str = "",
    user_memory: str = "",
    user_goals: str = "",
    entry_kind: str = "assistant_agent",
    current_time: str | None = None,
    extra_sections: Iterable[TurnContextSection | Mapping[str, Any]] | None = None,
    dropped_sections: Iterable[TurnContextDrop | Mapping[str, Any]] | None = None,
) -> TurnContext:
    """构建 TurnContext 模型（调用方需要 trace/log/ledger 时使用）。"""
    return TurnContext.build(
        entry_kind=entry_kind,
        long_term_memory=long_term_memory,
        user_memory=user_memory,
        user_goals=user_goals,
        current_time=current_time,
        extra_sections=extra_sections,
        dropped_sections=dropped_sections,
    )


def build_turn_context(
    *,
    long_term_memory: str = "",
    user_memory: str = "",
    user_goals: str = "",
    entry_kind: str = "assistant_agent",
    current_time: str | None = None,
    extra_sections: Iterable[TurnContextSection | Mapping[str, Any]] | None = None,
    dropped_sections: Iterable[TurnContextDrop | Mapping[str, Any]] | None = None,
) -> str:
    """组装本轮动态上下文：长期记忆 + 用户记忆 + 用户目标 + 新来源 + 当前时间。"""
    return build_turn_context_model(
        long_term_memory=long_term_memory,
        user_memory=user_memory,
        user_goals=user_goals,
        entry_kind=entry_kind,
        current_time=current_time,
        extra_sections=extra_sections,
        dropped_sections=dropped_sections,
    ).render()


def prepend_turn_context(content: Any, context: str) -> Any:
    """把动态上下文拼到用户消息内容之前，兼容纯文本与多模态 content。"""
    if not context:
        return content
    if isinstance(content, str):
        return f"{context}\n\n{content}" if content else context
    if isinstance(content, list):
        return [{"type": "text", "text": context}, *content]
    return f"{context}\n\n{content}"
