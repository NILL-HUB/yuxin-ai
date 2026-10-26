"""模型池计价 schema 契约：新字段必须能被请求解析并出现在响应中。

历史坑：service 单测直接传 dict，绕过了 marshmallow；schema 未登记的新字段会被静默丢弃，
表现为「前端选了单次计价，保存后仍是 token」。
"""
from werkzeug.datastructures import ImmutableMultiDict

from internal.schema.admin_model_pool_schema import (
    AdminModelResp,
    CreateAdminModelReq,
    UpdateAdminModelReq,
)


def _form(cls, pairs):
    return cls(formdata=ImmutableMultiDict(pairs), meta={"csrf": False})


def test_create_req_keeps_pricing_mode_and_per_call_peak_valley_fields():
    req = _form(CreateAdminModelReq, [
        ("provider", "openai"),
        ("model_name", "call-pv"),
        ("pricing_mode", "per_call"),
        ("peak_price_per_call", "0.300000"),
        ("peak_cost_per_call", "0.100000"),
        ("valley_price_per_call", "0.150000"),
        ("valley_cost_per_call", "0.080000"),
    ])

    assert req.validate(), req.errors
    assert req.data["pricing_mode"] == "per_call"
    assert req.data["peak_price_per_call"] == "0.300000"
    assert req.data["peak_cost_per_call"] == "0.100000"
    assert req.data["valley_price_per_call"] == "0.150000"
    assert req.data["valley_cost_per_call"] == "0.080000"


def test_update_req_accepts_pricing_mode_switch_back_to_token():
    req = _form(UpdateAdminModelReq, [
        ("pricing_mode", "token"),
        ("price_per_call", "0.200000"),
    ])

    assert req.validate(), req.errors
    assert req.data["pricing_mode"] == "token"
    assert req.data["price_per_call"] == "0.200000"


def test_create_req_rejects_unknown_pricing_mode():
    req = _form(CreateAdminModelReq, [
        ("provider", "openai"),
        ("model_name", "bad-mode"),
        ("pricing_mode", "hybrid"),
    ])

    assert not req.validate()
    assert "pricing_mode" in req.errors


def test_response_schema_exposes_pricing_mode_and_per_call_tiers():
    dumped = AdminModelResp().dump({
        "pricing_mode": "per_call",
        "peak_price_per_call": "0.300000",
        "peak_cost_per_call": "0.100000",
        "valley_price_per_call": "0.150000",
        "valley_cost_per_call": "0.080000",
    })

    assert dumped["pricing_mode"] == "per_call"
    assert dumped["peak_price_per_call"] == "0.300000"
    assert dumped["peak_cost_per_call"] == "0.100000"
    assert dumped["valley_price_per_call"] == "0.150000"
    assert dumped["valley_cost_per_call"] == "0.080000"


def test_response_schema_exposes_priority_and_fallback_model_id():
    """白名单漏字段会让前端“编辑→保存”把 priority/fallback_model_id 清零（P1 回归）。"""
    dumped = AdminModelResp().dump({
        "id": "m1",
        "priority": 7,
        "fallback_model_id": "m2",
    })

    assert dumped["priority"] == 7
    assert dumped["fallback_model_id"] == "m2"


def test_response_schema_returns_boolean_flags():
    dumped = AdminModelResp().dump({
        "peak_valley_enabled": True,
        "cache_pricing_enabled": False,
    })

    assert dumped["peak_valley_enabled"] is True
    assert dumped["cache_pricing_enabled"] is False

