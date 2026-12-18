"""TurnContext 单一权威守卫：Digest 不再直查 work_item 表。

背景（2026-12-18 真实模型实测）：TurnContext 关闭 work_items 来源后，回答仍能从
Digest 的 `_fetch_tasks` 读到 work_item（第二套注入路径绕过了开关）。活跃工作项
统一由 `TurnContextSourceService` 装配，Digest 仅保留图里的 task/todo 记忆。
"""
from __future__ import annotations

from uuid import uuid4

import internal.extension.database_extension as database_extension
from internal.service.memory.digest_manager import DigestManager


def test_digest_fetch_tasks_does_not_query_work_item_table(monkeypatch):
    accessed: list[str] = []

    class _ForbiddenSession:
        def __getattr__(self, name):
            accessed.append(name)
            raise AssertionError("Digest 不应再直查数据库 work_item")

    class _ForbiddenDB:
        session = _ForbiddenSession()

    monkeypatch.setattr(database_extension, "db", _ForbiddenDB())
    manager = DigestManager(redis_client=None)
    monkeypatch.setattr(manager, "_get_driver", lambda: None)

    assert manager._fetch_tasks(str(uuid4())) == "暂无待办任务"
    assert accessed == []
