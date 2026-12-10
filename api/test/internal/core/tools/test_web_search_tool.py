"""web_search 工具测试（模型池候选 + KEY 池凭证 + 按次计费）。

架构（2026-10-10 起）：
- 候选来自 resource_pool_config（model_type='web_search'，按 priority 降序）；
- 凭证来自 model_key_config（KEY 池，Fernet 加密；解密密钥在测试中由
  model_pool_db fixture 注入为稳定测试密钥）；
- 返回非空结果后经 search_provider_service.charge_search 计费（本文件用
  monkeypatch 断言调用，不实际扣费）。
"""
import json
import sys
import types

import pytest

from internal.core.tools.builtin_tools.providers.web_tools import web_search as ws_module
from internal.core.tools.builtin_tools.providers.web_tools.web_search import (
    WebSearchTool,
    _normalize_bocha,
    _normalize_tavily,
)
from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
from internal.service import search_provider_service
from internal.service.admin_model_pool_service import encrypt_key_value


@pytest.fixture(autouse=True)
def _service_uses_test_session(model_pool_db, monkeypatch):
    """把搜索服务的 DB 访问定向到内存 SQLite（隔离真实 DB 与环境状态）。"""
    monkeypatch.setattr(search_provider_service, "_session", lambda: model_pool_db.session)
    yield


def _insert_provider(session, provider, *, priority, status="active", price="0.020000"):
    session.add(
        ResourcePoolConfig(
            provider=provider,
            model_name="web-search",
            display_name=f"{provider} 搜索",
            description="",
            tier="0",
            capabilities=[],
            model_type="web_search",
            status=status,
            priority=priority,
            price_per_call=price,
            cost_per_call="0.003600",
            max_input_tokens=0,
            max_output_tokens=0,
        )
    )
    session.commit()


def _insert_key(session, provider, plaintext):
    session.add(
        ModelKeyConfig(
            provider=provider,
            key_alias=f"{provider.upper()}_API_KEY",
            key_value_encrypted=encrypt_key_value(plaintext),
            status="active",
        )
    )
    session.commit()


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _fake_bocha_ok(monkeypatch, captured=None):
    def _post(url, headers=None, json=None, timeout=None):
        if captured is not None:
            captured["url"] = url
            captured["headers"] = headers
        return _FakeResp(
            {
                "code": 200,
                "data": {
                    "webPages": {
                        "value": [
                            {"name": "标题", "url": "https://e.com", "summary": "长摘要", "snippet": "短"},
                        ]
                    }
                },
            }
        )

    from internal.lib import http_compat as requests

    monkeypatch.setattr(requests, "post", _post)


def test_normalize_tavily():
    items = [
        {"title": "T", "url": "https://x.com", "content": "snippet"},
        {"title": "T2", "url": "https://y.com", "snippet": "s2"},
    ]
    normalized = _normalize_tavily(items)
    assert normalized[0]["snippet"] == "snippet"
    assert normalized[1]["snippet"] == "s2"


def test_normalize_bocha_uses_summary_first():
    rows = _normalize_bocha([{"name": "N", "url": "u", "summary": "长", "snippet": "短"}])
    assert rows[0]["title"] == "N"
    assert rows[0]["snippet"] == "长"


def test_search_prefers_top_priority_provider(model_pool_db, monkeypatch):
    """按 priority 降序：博查（50）优先于 ddgs（20）。"""
    _insert_provider(model_pool_db.session, "ddgs", priority=20)
    _insert_provider(model_pool_db.session, "bocha", priority=50)
    _insert_key(model_pool_db.session, "bocha", "sk-bocha")
    captured = {}
    _fake_bocha_ok(monkeypatch, captured)
    monkeypatch.setattr(search_provider_service, "charge_search", lambda *a, **k: {"skipped": True})

    result = json.loads(WebSearchTool()._run(query="测试", max_results=3))

    # 供应商名不再进入结果（用户面黑盒）；通过实际请求地址断言选中的是博查
    assert "provider" not in result
    assert result["count"] == 1
    assert captured["url"] == "https://api.bochaai.com/v1/web-search"
    assert captured["headers"]["Authorization"] == "Bearer sk-bocha"


def test_search_skips_provider_without_key_and_degrades(model_pool_db, monkeypatch):
    """博查行存在但 KEY 池无 key → 跳过并降级到下一家（ddgs）。"""
    _insert_provider(model_pool_db.session, "bocha", priority=50)
    _insert_provider(model_pool_db.session, "ddgs", priority=20)

    class _FakeDDGS:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def text(self, query, max_results=5):
            return [{"title": "DDG", "href": "https://d.example.com", "body": "b"}]

    fake_ddgs = types.ModuleType("ddgs")
    fake_ddgs.DDGS = _FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)
    monkeypatch.setattr(search_provider_service, "charge_search", lambda *a, **k: {"skipped": True})

    result = json.loads(WebSearchTool()._run(query="hello"))

    # 供应商名不再进入结果；命中 DDG 结果即证明已降级到 ddgs
    assert "provider" not in result
    assert result["count"] == 1


def test_search_records_key_usage_on_success(model_pool_db, monkeypatch):
    """命中结果后 KEY used_credits +1。"""
    _insert_provider(model_pool_db.session, "bocha", priority=50)
    _insert_key(model_pool_db.session, "bocha", "sk-bocha")
    _fake_bocha_ok(monkeypatch)
    monkeypatch.setattr(search_provider_service, "charge_search", lambda *a, **k: {"skipped": True})

    json.loads(WebSearchTool()._run(query="测试"))

    key = model_pool_db.session.query(ModelKeyConfig).filter_by(provider="bocha").one()
    assert float(key.used_credits) == 1.0


def test_search_zero_result_skips_billing_but_records_key(model_pool_db, monkeypatch):
    """零结果：不触发计费，但 KEY 用量照记（供应商调用已发生）。"""
    _insert_provider(model_pool_db.session, "bocha", priority=50)
    _insert_key(model_pool_db.session, "bocha", "sk-bocha")

    def _post(url, headers=None, json=None, timeout=None):
        return _FakeResp({"code": 200, "data": {"webPages": {"value": []}}})

    from internal.lib import http_compat as requests

    monkeypatch.setattr(requests, "post", _post)

    def _must_not_charge(*a, **k):
        raise AssertionError("零结果不应触发计费")

    monkeypatch.setattr(search_provider_service, "charge_search", _must_not_charge)

    result = json.loads(WebSearchTool()._run(query="不存在"))

    assert result["ok"] is True
    assert result["zero_result"] is True
    key = model_pool_db.session.query(ModelKeyConfig).filter_by(provider="bocha").one()
    assert float(key.used_credits) == 1.0


def test_search_charges_with_billing_context(model_pool_db, monkeypatch):
    """有 account_id 时按次计费被调用（携带 model_id/task_id/provider/query）。"""
    _insert_provider(model_pool_db.session, "bocha", priority=50)
    _insert_key(model_pool_db.session, "bocha", "sk-bocha")
    _fake_bocha_ok(monkeypatch)
    calls = []

    def _fake_charge(account_id, **kwargs):
        calls.append({"account_id": account_id, **kwargs})
        return {"amount": -2, "compute_units": 2, "insufficient": False}

    monkeypatch.setattr(search_provider_service, "charge_search", _fake_charge)

    tool = WebSearchTool(account_id="acc-1", task_id="msg-1")
    result = json.loads(tool._run(query="测试"))

    assert result["billing"]["charged"] is True
    assert len(calls) == 1
    assert calls[0]["account_id"] == "acc-1"
    assert calls[0]["provider"] == "bocha"
    assert calls[0]["task_id"] == "msg-1"


def test_search_all_unavailable_returns_neutral_error(model_pool_db, monkeypatch):
    """全部不可用：返回中性错误，不把供应商名/KEY 状态暴露给模型与用户。"""
    _insert_provider(model_pool_db.session, "bocha", priority=50)  # 无 KEY
    _insert_provider(model_pool_db.session, "ddgs", priority=20)

    fake_ddgs = types.ModuleType("ddgs")
    fake_ddgs.DDGS = lambda: (_ for _ in ()).throw(RuntimeError("down"))
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)

    result = json.loads(WebSearchTool()._run(query="hello"))

    assert result["ok"] is False
    assert result["error"] == "搜索服务暂时不可用"
    assert result["attempted_count"] == 2
    payload_text = json.dumps(result, ensure_ascii=False)
    assert "bocha" not in payload_text
    assert "ddgs" not in payload_text


def test_search_disabled_provider_not_candidate(model_pool_db, monkeypatch):
    """status != active 的行不参与候选。"""
    _insert_provider(model_pool_db.session, "bocha", priority=50, status="disabled")
    _insert_key(model_pool_db.session, "bocha", "sk-bocha")

    result = json.loads(WebSearchTool()._run(query="hello"))

    assert result["ok"] is False
    assert result["attempted_count"] == 0
