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


class _QJoin(_Q):
    def join(self, *_a, **_kw):
        return self


class _Session:
    def __init__(self, bases, partitions, tags=None, groups=None):
        self._bases = bases
        self._partitions = partitions
        self._tags = tags or []
        self._groups = groups or []
        self.calls = 0

    def query(self, *_a, **_kw):
        self.calls += 1
        if self.calls == 1:
            return _Q(self._bases)
        if self.calls == 2:
            return _Q(self._partitions)
        if self.calls == 3:
            return _QJoin(self._tags)
        return _Q(self._groups)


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
    tag = SimpleNamespace(id=uuid4(), name="重点库")
    group = SimpleNamespace(
        id=uuid4(), name="产品图集", knowledge_base_id=kb.id, cover_document_id=None
    )
    session = _Session([kb], [part], [(kb.id, tag)], [group])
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
    assert item["tags"] == [{"id": str(tag.id), "name": "重点库"}]
    assert item["image_groups"] == [
        {"id": str(group.id), "name": "产品图集", "cover_document_id": ""}
    ]


def test_list_knowledge_bases_requires_account(monkeypatch):
    monkeypatch.setattr(list_module, "_load_account", lambda _aid: None)
    payload = json.loads(ListKnowledgeBasesTool(account_id="missing")._run())
    assert payload["ok"] is False
    assert "账号" in payload["error"]
