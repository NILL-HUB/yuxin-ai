"""list_knowledge_bases 内置工具测试：可见范围 + 分区信息 + 系统提示词库排除。"""
import json
from types import SimpleNamespace
from uuid import uuid4

import internal.extension.database_extension as database_extension
import importlib

list_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.knowledge_base_tools.list_knowledge_bases"
)
from internal.core.tools.builtin_tools.providers.knowledge_base_tools.list_knowledge_bases import (
    ListKnowledgeBasesTool,
)


class _Q:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a, **_kw):
        return self

    def order_by(self, *_a, **_kw):
        return self

    def all(self):
        return self._rows


class _Session:
    def __init__(self, bases, partitions):
        self._bases = bases
        self._partitions = partitions
        self.calls = 0

    def query(self, *_a, **_kw):
        self.calls += 1
        if self.calls == 1:
            return _Q(self._bases)
        return _Q(self._partitions)


def test_list_knowledge_bases_returns_bases_and_partitions(monkeypatch):
    account_id = str(uuid4())
    kb = SimpleNamespace(
        id=uuid4(),
        name="视频素材库",
        description="my",
        knowledge_scope="user_content",
        base_type="video",
        partition_mode="date_month",
        storage_location="cloud",
    )
    part = SimpleNamespace(
        id=uuid4(),
        name="2026-12",
        partition_key="2026-12",
        parent_id=None,
        knowledge_base_id=kb.id,
    )
    session = _Session([kb], [part])
    monkeypatch.setattr(list_module, "_load_account", lambda _aid: SimpleNamespace(id=account_id))
    monkeypatch.setattr(database_extension, "db", SimpleNamespace(session=session))

    payload = json.loads(
        ListKnowledgeBasesTool(account_id=account_id)._run(include_system=False)
    )

    assert payload["ok"] is True
    assert payload["count"] == 1
    item = payload["knowledge_bases"][0]
    assert item["id"] == str(kb.id)
    assert item["name"] == "视频素材库"
    assert item["partitions"][0]["partition_key"] == "2026-12"


def test_list_knowledge_bases_requires_account(monkeypatch):
    monkeypatch.setattr(list_module, "_load_account", lambda _aid: None)
    payload = json.loads(ListKnowledgeBasesTool(account_id="missing")._run())
    assert payload["ok"] is False
    assert "账号" in payload["error"]
