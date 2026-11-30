"""session 作用域退出时必须收尾空读事务（修 idle in transaction 累积）。

## 真实故障（2026-11-30 生产实测）

Celery 侧 13 个连接停在 `idle in transaction`，最长 **73 分钟**，把连接池
与表锁占死。连锁后果：
1. 迁移的 `ALTER TABLE` 拿不到排他锁 → 卡在 "Running upgrade" 不动
2. 工具候选收集 30s statement timeout（抢不到连接）
3. 超时异常被吞且不回滚 → 41 次事务中毒 → 整轮对话失败

## 根因

`_exit_scope()` 在 `pre_existing is True`（调用方已持有 session，如 Celery
任务）时**直接 return，什么都不做**。而内层只读查询会让 SQLAlchemy
autobegin 开启事务；没人收尾 → 连接就挂在 `idle in transaction`。

## 修复的安全边界（本文件锁死）

「不归还 session」是对的（避免回滚调用方业务写），但**空读事务必须收尾**：
- 有 pending 写（`session.new/dirty/deleted` 非空）→ **什么都不做**
- 无法判定 → **什么都不做**
- 三者皆空 → rollback（只丢弃 SELECT 开启的空事务）
"""
from unittest.mock import MagicMock

import pytest

from internal.lib import runtime_context


@pytest.fixture(autouse=True)
def _reset_thread_state():
    """每个用例前后清空线程状态，避免 depth/pre_existing 串场。"""
    runtime_context._thread_state.depth = 0
    runtime_context._thread_state.pre_existing = None
    yield
    runtime_context._thread_state.depth = 0
    runtime_context._thread_state.pre_existing = None


def _fake_db(session):
    """注入假 db（runtime_context 内部动态 import db）。"""
    import sys
    import types

    module = sys.modules.get("internal.extension.database_extension")
    if module is None:
        module = types.ModuleType("internal.extension.database_extension")
        sys.modules["internal.extension.database_extension"] = module
    original = getattr(module, "db", None)
    module.db = MagicMock(session=session)
    return module, original


def test_exit_scope_rolls_back_idle_read_transaction_when_pre_existing(monkeypatch):
    """pre_existing=True 且无 pending 写 → 必须 rollback 收尾空事务。"""
    session = MagicMock()
    session.new = set()
    session.dirty = set()
    session.deleted = set()
    module, original = _fake_db(session)

    # 模拟：进入 scope 前 session 已存在（Celery 任务场景）
    runtime_context._thread_state.depth = 1
    runtime_context._thread_state.pre_existing = True
    try:
        runtime_context._exit_scope()
    finally:
        if original is not None:
            module.db = original

    session.rollback.assert_called_once()
    # 关键：不得 remove（归还不是我们的责任）
    session.remove.assert_not_called()


def test_exit_scope_does_not_touch_transaction_with_pending_writes():
    """有未提交业务写时不得 rollback（否则静默写丢失）。"""
    session = MagicMock()
    session.new = {"pending-row"}
    session.dirty = set()
    session.deleted = set()
    module, original = _fake_db(session)

    runtime_context._thread_state.depth = 1
    runtime_context._thread_state.pre_existing = True
    try:
        runtime_context._exit_scope()
    finally:
        if original is not None:
            module.db = original

    session.rollback.assert_not_called()
    session.remove.assert_not_called()


def test_exit_scope_does_not_touch_transaction_when_dirty():
    """dirty（已修改未提交）同样不得回滚。"""
    session = MagicMock()
    session.new = set()
    session.dirty = {"modified-row"}
    session.deleted = set()
    module, original = _fake_db(session)

    runtime_context._thread_state.depth = 1
    runtime_context._thread_state.pre_existing = True
    try:
        runtime_context._exit_scope()
    finally:
        if original is not None:
            module.db = original

    session.rollback.assert_not_called()


def test_exit_scope_releases_when_session_not_pre_existing():
    """pre_existing=False（session 由本作用域创建）→ 正常归还。"""
    session = MagicMock()
    session.new = set()
    session.dirty = set()
    session.deleted = set()
    module, original = _fake_db(session)

    runtime_context._thread_state.depth = 1
    runtime_context._thread_state.pre_existing = False
    try:
        runtime_context._exit_scope()
    finally:
        if original is not None:
            module.db = original

    session.remove.assert_called_once()


def test_end_idle_read_transaction_swallows_errors():
    """收尾失败绝不能反噬业务主流程。"""
    session = MagicMock()
    session.new = set()
    session.dirty = set()
    session.deleted = set()
    session.rollback.side_effect = RuntimeError("connection gone")
    module, original = _fake_db(session)

    try:
        runtime_context._end_idle_read_transaction()  # 不应抛
    finally:
        if original is not None:
            module.db = original
