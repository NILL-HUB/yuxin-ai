"""平台回收站工具测试（不触 DB / 真实服务）。"""
import json
from datetime import datetime
from uuid import uuid4

import app.http.module as module_app
from internal.core.tools.builtin_tools.providers.recycle_bin_tools import (
    list_recycle_bin_items,
    purge_recycle_bin_item,
)


class _Item:
    id = 7
    resource_type = "knowledge_document"
    resource_name = "a.txt"
    size_bytes = 2048
    status = "pending"
    deleted_by_type = "user"
    deleted_at = datetime(2026, 10, 1, 8, 0, 0)
    expire_at = datetime(2026, 10, 31, 8, 0, 0)


class _FakeService:
    def __init__(self):
        self.list_kwargs = None
        self.purged = None

    def list_user_items(self, **kwargs):
        self.list_kwargs = kwargs
        return {"items": [_Item()], "total": 1}

    def user_recycle_usage(self, _account_id):
        return {
            "pending_bytes": 2048,
            "cap_bytes": 1073741824,
            "cap_percent": 20,
            "auto_purge_enabled": True,
        }

    def purge_user_item(self, item_id, account_id):
        self.purged = (item_id, account_id)
        return {
            "id": item_id,
            "resource_type": "knowledge_document",
            "resource_name": "a.txt",
            "released_bytes": 1024,
        }


def _patch_service(monkeypatch):
    service = _FakeService()
    monkeypatch.setattr(module_app.injector, "get", lambda cls: service, raising=False)
    return service


def test_list_tool_returns_items_and_passes_account(monkeypatch):
    service = _patch_service(monkeypatch)
    account_id = uuid4()
    tool = list_recycle_bin_items(account_id=str(account_id))

    payload = json.loads(tool._run(status="pending", page=1, page_size=10))

    assert payload["ok"] is True
    assert payload["total"] == 1
    assert payload["items"][0]["item_id"] == 7
    assert payload["items"][0]["size_bytes"] == 2048
    assert payload["usage"]["pending_bytes"] == 2048
    assert service.list_kwargs["account_id"] == account_id
    assert service.list_kwargs["page_size"] == 10


def test_purge_tool_calls_service_and_reports_released(monkeypatch):
    service = _patch_service(monkeypatch)
    account_id = uuid4()
    tool = purge_recycle_bin_item(account_id=str(account_id))

    payload = json.loads(tool._run(item_id=7))

    assert payload["ok"] is True
    assert payload["released_bytes"] == 1024
    assert service.purged[0] == 7
    assert service.purged[1] == account_id


def test_purge_tool_rejects_missing_item_or_account(monkeypatch):
    _patch_service(monkeypatch)
    tool = purge_recycle_bin_item(account_id=str(uuid4()))
    assert json.loads(tool._run(item_id=0))["ok"] is False
    assert json.loads(purge_recycle_bin_item()._run(item_id=7))["ok"] is False
