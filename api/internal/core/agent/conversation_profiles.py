"""对话入口 Profile 注册表（单一权威）。

同一套对话运行底座服务多种入口，但各入口的提示词策略、记忆域、工具域、
事件词表与安全边界不同：

- 用户端小钰助手（``assistant_agent``）注入小钰身份认知与用户域规则；
- 应用运行时入口（Web App / 微信 / OpenAPI / 分身 / A2A）只使用应用自身的
  ``preset_prompt``，**不注入**小钰身份认知；
- 开发者调试面（应用调试 / 管理端调试 / 提示词对比）使用应用草稿 ``preset_prompt``，
  保持中性 + ``technical`` 展示，不沾用户端人格；
- 管理端 Agent（``admin_agent``）使用 ``admin_agent/*.yaml`` 的工具化提示词，
  权限/预算/审计域与用户域隔离。

本模块把「entry_kind → 政策」集中声明，供派发/执行/守卫测试读取；禁止在各
service 内再手写入口分支或各自拼提示词策略。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ConversationSurface(str, Enum):
    """对话入口归属的域（决定提示词/权限/审计语义，不是 UI 皮肤）。"""

    USER_ASSISTANT = "user_assistant"
    APP_RUNTIME = "app_runtime"
    DEVELOPER_DEBUG = "developer_debug"
    ADMIN_AGENT = "admin_agent"


class PromptPolicy(str, Enum):
    """入口的提示词策略（唯一权威）。"""

    USER_PERSONA = "user_persona"  # 小钰身份认知 + 用户域规则（含系统知识库）
    APP_PRESET = "app_preset"  # 应用自身 preset_prompt（含技能/绑定附录）
    APP_DRAFT_PRESET = "app_draft_preset"  # 应用草稿 preset（调试面）
    PROMPT_COMPARE = "prompt_compare"  # 临时对比 prompt（无状态预览）
    ADMIN_TOOL_PROMPT = "admin_tool_prompt"  # 管理端工具化提示词（admin_agent/*.yaml）


class MemoryScope(str, Enum):
    """入口可读写的记忆主体。"""

    USER_ACCOUNT = "user_account"
    APP_OWNER_OR_CALLER = "app_owner_or_caller"
    DEBUG_RECALL = "debug_recall"
    ADMIN_AGENT = "admin_agent"
    NONE = "none"


class ToolDomain(str, Enum):
    """入口的工具域（装配来源与权限边界）。"""

    ASSISTANT = "assistant"
    APP_RUNTIME = "app_runtime"
    ADMIN_BOARD = "admin_board"


class EventVocabulary(str, Enum):
    """入口使用的前端事件词表（帧传输底座统一，事件名保持各端契约）。"""

    QUEUE_EVENT = "queue_event"
    ADMIN_AGENT_EVENT = "admin_agent_event"


@dataclass(frozen=True)
class ConversationProfile:
    """单个对话入口的声明式政策。"""

    entry_kind: str
    surface: ConversationSurface
    prompt_policy: PromptPolicy
    memory_scope: MemoryScope
    tool_domain: ToolDomain
    event_vocabulary: EventVocabulary
    allows_user_persona: bool
    run_managed: bool = True
    dispatchable: bool = True  # 是否允许服务端队列自动派发（run 化入口）

    def __post_init__(self) -> None:
        # 用户端人格只能出现在 user_assistant 域；其它域一旦声明允许即配置错误，
        # 在导入/注册期直接 fail loud，而不是运行时靠人工记忆避免。
        is_user_assistant = self.surface is ConversationSurface.USER_ASSISTANT
        if self.allows_user_persona and not is_user_assistant:
            raise ValueError(
                f"入口 {self.entry_kind} 属于 {self.surface.value}，不允许注入用户端人格"
            )
        if is_user_assistant and not self.allows_user_persona:
            raise ValueError(
                f"入口 {self.entry_kind} 是用户端助手，必须注入小钰身份认知"
            )

    @property
    def forbids_user_persona(self) -> bool:
        return not self.allows_user_persona


_PROFILES: tuple[ConversationProfile, ...] = (
    ConversationProfile(
        entry_kind="assistant_agent",
        surface=ConversationSurface.USER_ASSISTANT,
        prompt_policy=PromptPolicy.USER_PERSONA,
        memory_scope=MemoryScope.USER_ACCOUNT,
        tool_domain=ToolDomain.ASSISTANT,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=True,
    ),
    # 应用运行时（用户启动的应用对话 / 分享页 / 外部通道）
    ConversationProfile(
        entry_kind="web_app",
        surface=ConversationSurface.APP_RUNTIME,
        prompt_policy=PromptPolicy.APP_PRESET,
        memory_scope=MemoryScope.APP_OWNER_OR_CALLER,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
    ),
    ConversationProfile(
        entry_kind="wechat",
        surface=ConversationSurface.APP_RUNTIME,
        prompt_policy=PromptPolicy.APP_PRESET,
        memory_scope=MemoryScope.APP_OWNER_OR_CALLER,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
        run_managed=False,
        dispatchable=False,
    ),
    ConversationProfile(
        entry_kind="openapi",
        surface=ConversationSurface.APP_RUNTIME,
        prompt_policy=PromptPolicy.APP_PRESET,
        memory_scope=MemoryScope.APP_OWNER_OR_CALLER,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
        run_managed=False,
        dispatchable=False,
    ),
    ConversationProfile(
        entry_kind="persona",
        surface=ConversationSurface.APP_RUNTIME,
        prompt_policy=PromptPolicy.APP_PRESET,
        memory_scope=MemoryScope.APP_OWNER_OR_CALLER,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
        run_managed=False,
        dispatchable=False,
    ),
    ConversationProfile(
        entry_kind="public_a2a",
        surface=ConversationSurface.APP_RUNTIME,
        prompt_policy=PromptPolicy.APP_PRESET,
        memory_scope=MemoryScope.APP_OWNER_OR_CALLER,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
        run_managed=False,
        dispatchable=False,
    ),
    # 开发者 / 调试面（中性 + technical，不沾用户端人格）
    ConversationProfile(
        entry_kind="app_debug",
        surface=ConversationSurface.DEVELOPER_DEBUG,
        prompt_policy=PromptPolicy.APP_DRAFT_PRESET,
        memory_scope=MemoryScope.DEBUG_RECALL,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
    ),
    ConversationProfile(
        entry_kind="admin_debug",
        surface=ConversationSurface.DEVELOPER_DEBUG,
        prompt_policy=PromptPolicy.APP_DRAFT_PRESET,
        memory_scope=MemoryScope.DEBUG_RECALL,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
    ),
    ConversationProfile(
        entry_kind="prompt_compare",
        surface=ConversationSurface.DEVELOPER_DEBUG,
        prompt_policy=PromptPolicy.PROMPT_COMPARE,
        memory_scope=MemoryScope.DEBUG_RECALL,
        tool_domain=ToolDomain.APP_RUNTIME,
        event_vocabulary=EventVocabulary.QUEUE_EVENT,
        allows_user_persona=False,
        run_managed=False,
        dispatchable=False,
    ),
    # 管理端 Agent：工具化中性提示词，安全域独立
    ConversationProfile(
        entry_kind="admin_agent",
        surface=ConversationSurface.ADMIN_AGENT,
        prompt_policy=PromptPolicy.ADMIN_TOOL_PROMPT,
        memory_scope=MemoryScope.ADMIN_AGENT,
        tool_domain=ToolDomain.ADMIN_BOARD,
        event_vocabulary=EventVocabulary.ADMIN_AGENT_EVENT,
        allows_user_persona=False,
        run_managed=True,
        dispatchable=True,
    ),
)

PROFILES_BY_ENTRY_KIND: dict[str, ConversationProfile] = {
    profile.entry_kind: profile for profile in _PROFILES
}

# invoke_from（会话来源）→ 队列执行器 entry_kind。与 ChatRunDispatchService
# 的派发种类一一对应；未知/匿名来源默认归 assistant_agent（与历史行为一致）。
_INVOKE_FROM_TO_ENTRY_KIND: dict[str, str] = {
    "assistant_agent": "assistant_agent",
    "schedule": "assistant_agent",
    "sms": "assistant_agent",
    "debugger": "app_debug",
    "web_app": "web_app",
    "service_api": "openapi",
}


def get_conversation_profile(entry_kind: str) -> Optional[ConversationProfile]:
    return PROFILES_BY_ENTRY_KIND.get(str(entry_kind or "").strip())


def require_conversation_profile(entry_kind: str) -> ConversationProfile:
    profile = get_conversation_profile(entry_kind)
    if profile is None:
        raise ValueError(f"未知对话入口 entry_kind：{entry_kind!r}")
    return profile


def dispatchable_entry_kinds() -> frozenset[str]:
    """可由服务端队列自动派发的 run 化入口（单一权威）。"""
    return frozenset(
        profile.entry_kind
        for profile in _PROFILES
        if profile.run_managed and profile.dispatchable
    )


def entry_kind_for_invoke_from(invoke_from: str) -> str:
    """会话来源 → 队列执行器 entry_kind（给队列推断与守卫测试共用）。"""
    return _INVOKE_FROM_TO_ENTRY_KIND.get(str(invoke_from or "").strip(), "assistant_agent")
