"""人格隔离守卫（强制）：管理端 / 开发者端 / 应用运行时 prompt 绝不注入小钰人格。

来源：
- 管理端 Agent 提示词来自 `api/internal/core/prompts/admin_agent/*.yaml`（工具化中性）；
- 应用运行时 / 调试 / 微信 / OpenAPI / 分身 / A2A 只使用应用 preset 或草稿 preset；
- 用户端助手 `AssistantAgentService` 才注入系统知识库「身份认知」（小钰人设）。

守卫两层：
1. 源码层：非用户入口的 prompt 装配源码不得引用用户人格入口
   （`_get_system_knowledge_context` / `_build_assistant_system_prompt` / `seed_identity_persona`）；
2. 数据层：管理端 Agent YAML 提示词正文不得出现小钰/身份认知内容；
   用户端身份种子仍含小钰，防误删。
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[5]

NON_USER_PROMPT_BUILDER_FILES = (
    "api/internal/service/app_runtime_service.py",
    "api/internal/service/app_debug_service.py",
    "api/internal/service/web_app_service.py",
    "api/internal/service/wechat_service.py",
    "api/internal/service/openapi_service.py",
    "api/internal/service/persona_runtime_service.py",
    "api/internal/service/public_agent_a2a_service.py",
    "api/internal/service/admin_agent_chat_service.py",
    "api/internal/service/admin_agent_prompt_service.py",
    "api/internal/service/admin_agent_execution_service.py",
)

FORBIDDEN_USER_PERSONA_SOURCES = (
    "_get_system_knowledge_context",
    "_build_assistant_system_prompt",
    "seed_identity_persona",
    "persona_prompt_layers",
    "user_persona_expression_guidance",
)


def test_non_user_prompt_builders_never_reference_user_persona():
    for relative in NON_USER_PROMPT_BUILDER_FILES:
        source = (ROOT / relative).read_text(encoding="utf-8")
        for token in FORBIDDEN_USER_PERSONA_SOURCES:
            assert token not in source, (
                f"{relative} 不得引用用户端人格入口 {token}（管理端/开发者端必须工具化中性）"
            )


def test_admin_agent_prompt_yaml_contains_no_user_persona():
    prompt_dir = ROOT / "api/internal/core/prompts/admin_agent"
    files = sorted(prompt_dir.glob("*.yaml"))
    assert files, "admin_agent 提示词目录不应为空"
    for path in files:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        content = str(payload.get("content") or "")
        for token in ("小钰", "身份认知", "私人助理"):
            assert token not in content, (
                f"管理端 Agent 提示词 {path.name} 不得包含用户端人格内容：{token}"
            )


def test_user_assistant_still_owns_persona_injection():
    from internal.core.agent.conversation_profiles import require_conversation_profile

    assert require_conversation_profile("assistant_agent").allows_user_persona is True

    seed_source = (ROOT / "api/scripts/seed_identity_persona.py").read_text(encoding="utf-8")
    assert "你是小钰" in seed_source

    service_source = (ROOT / "api/internal/service/assistant_agent_service.py").read_text(
        encoding="utf-8"
    )
    assert "_get_system_knowledge_context" in service_source
    assert "_build_assistant_system_prompt" in service_source
