"""推理强度注入（apply_reasoning_effort）的映射与门槛测试。

依据 2026-10-28 实测：扩展网关（commandcode / opencode）接受
`off|low|medium|high|xhigh|max`，其中 `off` 会使 reasoning_tokens=0；
其他 OpenAI 兼容接口按保守集合 `low|medium|high` 处理。
"""
from types import SimpleNamespace

from internal.service.language_model_service import apply_reasoning_effort


def _llm(*, features=("agent_thought",), base_url="https://api.example.com/v1", **kwargs):
    return SimpleNamespace(
        features=list(features),
        model_kwargs=dict(kwargs),
        openai_api_base=base_url,
    )


def test_commandcode_gateway_maps_none_to_off_and_max_to_max():
    llm = _llm(base_url="https://api.commandcode.ai/provider/v1")

    apply_reasoning_effort(llm, "none")
    assert llm.model_kwargs["reasoning_effort"] == "off"

    apply_reasoning_effort(llm, "max")
    assert llm.model_kwargs["reasoning_effort"] == "max"

    apply_reasoning_effort(llm, "medium")
    assert llm.model_kwargs["reasoning_effort"] == "medium"


def test_opencode_gateway_is_treated_as_extended():
    llm = _llm(base_url="https://opencode.ai/zen/go/v1")

    apply_reasoning_effort(llm, "none")
    assert llm.model_kwargs["reasoning_effort"] == "off"
    apply_reasoning_effort(llm, "max")
    assert llm.model_kwargs["reasoning_effort"] == "max"


def test_generic_openai_gateway_caps_max_at_high_and_removes_on_none():
    llm = _llm(base_url="https://api.openai.com/v1", reasoning_effort="medium")

    apply_reasoning_effort(llm, "max")
    assert llm.model_kwargs["reasoning_effort"] == "high"

    apply_reasoning_effort(llm, "none")
    assert "reasoning_effort" not in llm.model_kwargs


def test_model_without_agent_thought_feature_is_untouched():
    llm = _llm(features=("tool_call",), base_url="https://api.commandcode.ai/provider/v1")

    apply_reasoning_effort(llm, "max")
    assert llm.model_kwargs == {}


def test_unknown_effort_value_is_ignored():
    llm = _llm(base_url="https://api.commandcode.ai/provider/v1", reasoning_effort="medium")

    apply_reasoning_effort(llm, "ultra")
    assert llm.model_kwargs["reasoning_effort"] == "medium"


def test_proxy_writes_to_underlying_model_kwargs():
    inner = _llm(base_url="https://api.commandcode.ai/provider/v1")
    proxy = SimpleNamespace(features=["agent_thought"], _model=inner)

    apply_reasoning_effort(proxy, "high")
    assert inner.model_kwargs["reasoning_effort"] == "high"


def test_deepseek_official_maps_none_to_none_and_disables_thinking():
    llm = _llm(base_url="https://api.deepseek.com/v1")

    apply_reasoning_effort(llm, "none")
    assert llm.model_kwargs["reasoning_effort"] == "none"
    assert llm.extra_body["thinking"] == {"type": "disabled"}

    apply_reasoning_effort(llm, "medium")
    assert llm.model_kwargs["reasoning_effort"] == "high"  # 官方兼容映射
    assert llm.extra_body["thinking"] == {"type": "enabled"}

    apply_reasoning_effort(llm, "max")
    assert llm.model_kwargs["reasoning_effort"] == "max"


def test_deepseek_official_preserves_existing_extra_body_keys():
    llm = _llm(base_url="https://api.deepseek.com/v1")
    llm.extra_body = {"custom_flag": True}

    apply_reasoning_effort(llm, "high")
    assert llm.extra_body["custom_flag"] is True
    assert llm.extra_body["thinking"] == {"type": "enabled"}
