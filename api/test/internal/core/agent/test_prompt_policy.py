"""PromptPolicy 运行时消费测试：人格/记忆表达层只能由 ConversationProfile 放开。"""

from __future__ import annotations

import pytest

from internal.core.agent import prompt_policy
from internal.core.agent.conversation_profiles import (
    entry_kind_for_invoke_from,
    require_conversation_profile,
)


@pytest.fixture(autouse=True)
def _stub_policy_prompts(monkeypatch):
    mapping = {
        prompt_policy.USER_PERSONA_EXPRESSION_PROMPT_KEY: "小钰表达纪律正文",
        prompt_policy.MEMORY_EXPRESSION_PROMPT_KEY: "记忆自然表达正文",
        prompt_policy.NARRATOR_TASK_PROMPT_KEY: "进度旁白任务正文",
    }
    monkeypatch.setattr(
        prompt_policy,
        "_load_policy_prompt",
        lambda key: mapping.get(key, ""),
    )


def test_persona_layers_only_for_user_assistant():
    layers = prompt_policy.persona_prompt_layers(
        "assistant_agent",
        system_knowledge="你是小钰（身份认知正文）",
    )

    assert [heading for heading, _ in layers] == [
        "## 小钰身份与人格（最高优先级；用户可见回复必须遵守）",
        "## 小钰表达纪律（主回答与进度旁白统一）",
        "## 记忆的自然表达",
    ]
    assert layers[0][1] == "你是小钰（身份认知正文）"
    assert layers[1][1] == "小钰表达纪律正文"
    assert layers[2][1] == "记忆自然表达正文"


@pytest.mark.parametrize(
    "entry_kind",
    [
        "web_app",
        "wechat",
        "openapi",
        "persona",
        "public_a2a",
        "app_debug",
        "admin_debug",
        "prompt_compare",
        "admin_agent",
    ],
)
def test_persona_layers_empty_for_non_user_entries(entry_kind):
    assert prompt_policy.persona_prompt_layers(
        entry_kind, system_knowledge="不应注入"
    ) == []
    assert prompt_policy.memory_expression_guidance(entry_kind) == ""


def test_narrator_prompt_shares_expression_only_for_user_assistant():
    user_prompt = prompt_policy.narrator_system_prompt(
        "assistant_agent", task_prompt="进度旁白任务正文"
    )
    assert "小钰表达纪律正文" in user_prompt
    assert "进度旁白任务正文" in user_prompt

    app_prompt = prompt_policy.narrator_system_prompt(
        "web_app", task_prompt="进度旁白任务正文"
    )
    assert app_prompt == "进度旁白任务正文"
    assert "小钰" not in app_prompt


def test_narrator_prompt_falls_back_to_yaml_task_prompt():
    prompt = prompt_policy.narrator_system_prompt("assistant_agent")
    assert "进度旁白任务正文" in prompt
    assert "小钰表达纪律正文" in prompt


def test_yaml_policy_prompts_exist_and_narrator_base_has_no_persona():
    from pathlib import Path

    import yaml
    import internal.core

    path = Path(internal.core.__file__).parent / "prompts" / "system_prompts.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    prompts = {item["key"]: str(item.get("content") or "") for item in data["prompts"]}

    assert "小钰" in prompts[prompt_policy.USER_PERSONA_EXPRESSION_PROMPT_KEY]
    memory = prompts[prompt_policy.MEMORY_EXPRESSION_PROMPT_KEY]
    assert "记忆" in memory
    assert "根据我的记忆" in memory
    narrator_base = prompts[prompt_policy.NARRATOR_TASK_PROMPT_KEY]
    assert "小钰" not in narrator_base
    assert "进度旁白" in narrator_base


def test_invoke_from_mapping_covers_runtime_values():
    assert entry_kind_for_invoke_from("assistant_agent") == "assistant_agent"
    assert entry_kind_for_invoke_from("schedule") == "assistant_agent"
    assert entry_kind_for_invoke_from("sms") == "assistant_agent"
    assert entry_kind_for_invoke_from("debugger") == "app_debug"
    assert entry_kind_for_invoke_from("web_app") == "web_app"
    assert entry_kind_for_invoke_from("service_api") == "openapi"
    assert require_conversation_profile(
        entry_kind_for_invoke_from("service_api")
    ).allows_user_persona is False


def test_assistant_system_prompt_layers_persona_before_operational_rules(monkeypatch):
    from types import SimpleNamespace

    from internal.core.agent import prompt_policy as policy_mod
    from internal.service import assistant_agent_service as svc_mod
    from internal.service.assistant_agent_service import AssistantAgentService
    from internal.service.system_prompt_library_service import SystemPromptLibraryService

    monkeypatch.setattr(
        svc_mod,
        "_get_system_knowledge_context",
        lambda _db: "你是小钰，用户身边的私人助理。",
    )
    monkeypatch.setattr(
        svc_mod, "_get_markdown_preset_prompt", lambda: "MARKDOWN_PRESET"
    )
    policy_prompts = {
        policy_mod.USER_PERSONA_EXPRESSION_PROMPT_KEY: "EXPRESSION_LAYER",
        policy_mod.MEMORY_EXPRESSION_PROMPT_KEY: "MEMORY_LAYER",
    }
    monkeypatch.setattr(
        policy_mod, "_load_policy_prompt", lambda key: policy_prompts.get(key, "")
    )
    monkeypatch.setattr(
        SystemPromptLibraryService,
        "get_prompt_or_default",
        lambda self, key: "FRESHNESS_RULE" if key == "freshness_policy" else "",
    )

    service = AssistantAgentService.__new__(AssistantAgentService)
    service.db = SimpleNamespace()
    monkeypatch.setattr(service, "_build_tool_awareness_section", lambda *_a, **_k: "")
    monkeypatch.setattr(service, "_build_director_section", lambda *_a, **_k: "")

    prompt = service._build_assistant_system_prompt()

    assert "## 小钰身份与人格（最高优先级；用户可见回复必须遵守）" in prompt
    assert "你是小钰，用户身边的私人助理。" in prompt
    assert "EXPRESSION_LAYER" in prompt
    assert "MEMORY_LAYER" in prompt
    assert (
        prompt.index("小钰身份与人格")
        < prompt.index("MARKDOWN_PRESET")
        < prompt.index("FRESHNESS_RULE")
    )
    # 系统知识库不再作为末尾的独立「系统知识库（必须遵守）」块重复注入
    assert "系统知识库（必须遵守）" not in prompt


def test_persona_system_prompt_reuses_expression_without_memory_by_default():
    prompt = prompt_policy.persona_system_prompt(
        "assistant_agent", task_prompt="TASK_BODY"
    )
    assert "小钰表达纪律正文" in prompt
    assert "TASK_BODY" in prompt
    assert "记忆自然表达正文" not in prompt

    non_user = prompt_policy.persona_system_prompt(
        "web_app", task_prompt="TASK_BODY"
    )
    assert non_user == "TASK_BODY"
    assert "小钰" not in non_user


def test_intro_prompt_template_has_no_hardcoded_persona():
    from pathlib import Path

    import yaml
    import internal.core

    path = Path(internal.core.__file__).parent / "prompts" / "system_prompts.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    prompts = {item["key"]: str(item.get("content") or "") for item in data["prompts"]}
    intro = prompts["assistant_agent_introduction"]

    assert "你是小钰" not in intro
    assert "Markdown" in intro
    assert "优先" in intro


def test_intro_prompt_messages_consume_prompt_policy(monkeypatch):
    from types import SimpleNamespace

    from internal.service.assistant_agent_service import AssistantAgentService
    from internal.service.system_prompt_library_service import SystemPromptLibraryService

    monkeypatch.setattr(
        SystemPromptLibraryService,
        "get_prompt_or_default",
        lambda self, key: (
            "INTRO_TASK {display_name}"
            if key == "assistant_agent_introduction"
            else ""
        ),
    )
    messages = AssistantAgentService._build_introduction_prompt_messages(
        account=SimpleNamespace(name="小测"),
        summary="近期偏好",
        messages=[],
    )
    system_content = messages[0].content

    assert "## 小钰表达纪律（主回答与进度旁白统一）" in system_content
    assert "小钰表达纪律正文" in system_content
    assert "INTRO_TASK 小测" in system_content
    # 开场介绍是一次性格式模板，不注入记忆块指导
    assert "记忆自然表达正文" not in system_content


def test_function_call_agent_wires_narrator_entry_kind():
    import inspect

    from internal.core.agent.agents.function_call_agent import FunctionCallAgent

    source = inspect.getsource(FunctionCallAgent._schedule_turn_narration)
    assert "entry_kind_for_invoke_from" in source
    assert "entry_kind=entry_kind" in source
