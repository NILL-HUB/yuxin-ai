"""对话入口 Profile 注册表测试（单一权威与政策分层）。"""

import pytest

from internal.core.agent.conversation_profiles import (
    ConversationProfile,
    ConversationSurface,
    EventVocabulary,
    MemoryScope,
    PromptPolicy,
    ToolDomain,
    dispatchable_entry_kinds,
    entry_kind_for_invoke_from,
    get_conversation_profile,
    require_conversation_profile,
)


def test_only_user_assistant_allows_user_persona():
    user = require_conversation_profile("assistant_agent")
    assert user.surface is ConversationSurface.USER_ASSISTANT
    assert user.allows_user_persona is True
    assert user.prompt_policy is PromptPolicy.USER_PERSONA
    assert user.memory_scope is MemoryScope.USER_ACCOUNT
    assert user.tool_domain is ToolDomain.ASSISTANT

    for entry_kind in (
        "web_app",
        "wechat",
        "openapi",
        "persona",
        "public_a2a",
        "app_debug",
        "admin_debug",
        "prompt_compare",
        "admin_agent",
    ):
        profile = require_conversation_profile(entry_kind)
        assert profile.allows_user_persona is False, entry_kind
        assert profile.forbids_user_persona is True, entry_kind


def test_admin_agent_profile_is_tool_like_and_event_isolated():
    profile = require_conversation_profile("admin_agent")

    assert profile.surface is ConversationSurface.ADMIN_AGENT
    assert profile.prompt_policy is PromptPolicy.ADMIN_TOOL_PROMPT
    assert profile.memory_scope is MemoryScope.ADMIN_AGENT
    assert profile.tool_domain is ToolDomain.ADMIN_BOARD
    assert profile.event_vocabulary is EventVocabulary.ADMIN_AGENT_EVENT
    assert profile.allows_user_persona is False


def test_app_runtime_and_debug_profiles_use_app_prompts_not_persona():
    app_runtime = require_conversation_profile("web_app")
    assert app_runtime.surface is ConversationSurface.APP_RUNTIME
    assert app_runtime.prompt_policy is PromptPolicy.APP_PRESET

    debug = require_conversation_profile("app_debug")
    assert debug.surface is ConversationSurface.DEVELOPER_DEBUG
    assert debug.prompt_policy is PromptPolicy.APP_DRAFT_PRESET

    compare = require_conversation_profile("prompt_compare")
    assert compare.surface is ConversationSurface.DEVELOPER_DEBUG
    assert compare.prompt_policy is PromptPolicy.PROMPT_COMPARE
    assert compare.run_managed is False


def test_profile_rejects_persona_outside_user_assistant_surface():
    with pytest.raises(ValueError):
        ConversationProfile(
            entry_kind="bogus",
            surface=ConversationSurface.APP_RUNTIME,
            prompt_policy=PromptPolicy.APP_PRESET,
            memory_scope=MemoryScope.APP_OWNER_OR_CALLER,
            tool_domain=ToolDomain.APP_RUNTIME,
            event_vocabulary=EventVocabulary.QUEUE_EVENT,
            allows_user_persona=True,
        )


def test_dispatchable_entry_kinds_covers_all_run_managed_entries():
    kinds = dispatchable_entry_kinds()
    assert {"assistant_agent", "app_debug", "web_app", "admin_debug", "admin_agent"} <= kinds
    # 非 run 化入口不得出现在服务端自动派发白名单
    assert "prompt_compare" not in kinds
    assert "wechat" not in kinds
    assert "openapi" not in kinds


@pytest.mark.parametrize(
    "invoke_from,expected",
    [
        ("assistant_agent", "assistant_agent"),
        ("schedule", "assistant_agent"),
        ("debugger", "app_debug"),
        ("web_app", "web_app"),
        ("unknown", "assistant_agent"),
    ],
)
def test_entry_kind_for_invoke_from(invoke_from, expected):
    assert entry_kind_for_invoke_from(invoke_from) == expected


def test_unknown_profile_returns_none_and_require_raises():
    assert get_conversation_profile("nope") is None
    with pytest.raises(ValueError):
        require_conversation_profile("nope")
