from types import SimpleNamespace

from internal.core.billing.pricing_engine import PricingEngine
from internal.service.persona_capability_service import PersonaCapabilityService
from internal.service.persona_service import PersonaService


def test_plan_fixed_credits_keeps_single_billing_basis():
    plan = PricingEngine.plan_fixed_credits(sell_credits=7, quantity=1, unit="call")
    assert plan.sell_credits == 7
    assert plan.cost_credits == 0
    assert plan.margin_credits == 7
    assert plan.billing_basis == "per_call"
    assert plan.quantity == 1
    assert plan.unit == "call"


def test_merge_capability_tools_dedupes_and_keeps_params():
    snapshots = [
        {
            "tools": [
                {"type": "builtin_tool", "provider_id": "web_tools", "tool_id": "web_search", "params": {"a": 1}},
                {"type": "builtin_tool", "provider_id": "web_tools", "tool_id": "web_search", "params": {"a": 2}},
            ]
        },
        {
            "tools": [
                {"type": "builtin_tool", "provider_id": "gaode", "tool_id": "gaode_weather", "params": {}},
            ]
        },
    ]
    merged = PersonaCapabilityService.merge_tools(snapshots)
    assert [item["tool_id"] for item in merged] == ["web_search", "gaode_weather"]
    assert merged[0]["params"] == {"a": 1}


def test_render_preset_prompt_contains_method_and_boundaries():
    prompt = PersonaService._render_preset_prompt(
        name="报价审核助手",
        description="帮销售核对报价",
        methodology={
            "goal": "减少报价错误",
            "scenarios": ["客户询价"],
            "not_scenarios": ["法律意见"],
            "steps": ["确认型号", "核对折扣"],
            "rules": ["折扣超过 15% 提醒人工"],
            "inputs": "产品型号",
            "outputs": "核对结论",
            "examples": [{"input": "A100 10 台", "output": "折扣 10% 可执行"}],
        },
        snapshots=[{"name": "联网搜索"}],
    )
    assert "报价审核助手" in prompt
    assert "确认型号" in prompt
    assert "法律意见" in prompt
    assert "折扣超过 15% 提醒人工" in prompt
    assert "联网搜索" in prompt


def test_validate_publish_ready_requires_method_and_not_scenarios():
    service = PersonaService(
        db=None,
        app_service=None,
        app_config_service=None,
        capability_service=None,
    )
    service._price_range = lambda: (1, 50)  # type: ignore[method-assign]
    listing = SimpleNamespace(app=SimpleNamespace(name="测试分身"))
    version = SimpleNamespace(
        name="测试分身",
        methodology={
            "goal": "目标",
            "scenarios": ["场景"],
            "not_scenarios": [],
            "steps": ["步骤"],
        },
        price_credits=3,
    )
    reasons = service._validate_publish_ready(listing, version)
    assert reasons == ["请至少填写一个不适用场景"]

    version.methodology["not_scenarios"] = ["不适用"]
    assert service._validate_publish_ready(listing, version) == []


def test_render_preset_prompt_supports_l2_flow_and_l3_prompt_append():
    prompt = PersonaService._render_preset_prompt(
        name="编排分身",
        description="验证 L2/L3",
        methodology={
            "goal": "验证",
            "scenarios": ["测试"],
            "not_scenarios": ["生产"],
            "steps": [],
            "flow": [
                {"step": "查询价格表", "capability": "web_search", "output": "价格"},
                {"step": "核对折扣", "capability": "", "output": "结论"},
            ],
            "rules": [],
            "inputs": "",
            "outputs": "",
            "prompt_append": "只输出 Markdown 表格",
        },
        snapshots=[],
    )
    assert "查询价格表（能力：web_search）" in prompt
    assert "核对折扣" in prompt
    assert "只输出 Markdown 表格" in prompt


def test_validate_publish_ready_accepts_flow_without_plain_steps():
    service = PersonaService(
        db=None,
        app_service=None,
        app_config_service=None,
        capability_service=None,
    )
    service._price_range = lambda: (1, 50)  # type: ignore[method-assign]
    listing = SimpleNamespace(app=SimpleNamespace(name="编排分身"))
    version = SimpleNamespace(
        name="编排分身",
        methodology={
            "goal": "目标",
            "scenarios": ["场景"],
            "not_scenarios": ["不适用"],
            "steps": [],
            "flow": [{"step": "第一步", "capability": "web_search", "output": ""}],
        },
        price_credits=2,
    )
    assert service._validate_publish_ready(listing, version) == []


def test_guide_payload_parser_accepts_ai_message_content():
    from langchain_core.messages import AIMessage
    from internal.service.persona_guide_service import PersonaGuideService

    payload = PersonaGuideService._parse_payload(
        AIMessage(
            content='{"name":"测试分身","description":"测试","methodology":{"goal":"目标","scenarios":["场景"],"not_scenarios":["不适用"],"steps":["步骤"],"rules":[],"inputs":"","outputs":""},"capability_keys":["web_search"]}'
        )
    )
    assert payload is not None
    assert payload["name"] == "测试分身"
    assert payload["capability_keys"] == ["web_search"]
