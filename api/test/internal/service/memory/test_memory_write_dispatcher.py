"""记忆写入分发器（单一入口）与 Celery 任务的不变量。

背景（2026-11-12）：对话结束后的记忆写入此前有**三套写法**：
1. `assistant_agent_service` —— 裸 `Thread(daemon=True)` + `app_session_scope`
2. `admin_agent_chat_service` —— 又复制了一份裸线程
3. `web_app_service` —— 同步调用（拖慢 worker 收尾）

三者共同问题：进程重启即丢（无持久化）、LLM 429/超时被 `except: warning` 吞掉
（无重试）、线程数无上限（无界并发）。

收敛为 `MemoryWriteDispatcher.enqueue_*` → Celery `memory` 队列（持久 + 有限重试 +
固定并发）。本测试固定四条不变量：

1. **参数契约**：enqueue_* 传给任务的参数完整且类型正确（owner 主体不靠猜测）；
2. **故障不丢**：broker 不可用时降级为**本地同步执行**并记 error（唯一降级路径）；
3. **任务语义**：任务内做账号/子会话校验，再调 `write_from_conversation` /
   `write_admin_conversation`，并在失败时重试；
4. **不允许第二套入口**：三入口都只调 dispatcher（由接线测试保证）。
"""

from __future__ import annotations

import pytest


class _FakeSendTask:
    """记录 send_task 调用的替身（2026-12-01：派发改用 celery_app.send_task）。"""

    def __init__(self, boom: bool = False):
        self.calls: list[dict] = []
        self._boom = boom

    def __call__(self, name, *, kwargs=None, queue=None):
        if self._boom:
            raise RuntimeError("broker down")
        self.calls.append(kwargs or {})
        from types import SimpleNamespace
        return SimpleNamespace(id="task-id-1")


def test_enqueue_user_passes_full_contract(monkeypatch):
    """用户端：参数完整（account/query/answer/conversation/allow_long_term）。"""
    from internal.service.memory import memory_write_dispatcher as mod
    from app.http.celery_app import celery_app
    from app.http.celery_app import celery_app

    fake = _FakeSendTask()
    monkeypatch.setattr(
        celery_app, "send_task", fake, raising=False
    )

    mod.MemoryWriteDispatcher.enqueue_user(
        account_id="acc-1",
        query="我住杭州",
        ai_response="记住了",
        conversation_id="conv-1",
        allow_long_term=False,
    )

    assert fake.calls == [
        {
            "subject": "user",
            "account_id": "acc-1",
            "query": "我住杭州",
            "ai_response": "记住了",
            "conversation_id": "conv-1",
            "allow_long_term": False,
            "message_id": "",
            "invoke_from": "",
            "source_kind": "user_message",
            "fact_confidence": 0.9,
            "image_urls": [],
            "audio_urls": [],
            "video_urls": [],
        }
    ]


def test_enqueue_user_carries_invoke_from(monkeypatch):
    """定时任务来源必须随消息携带：执行期回查会话行可能因会话已清理而漏判。"""
    from internal.service.memory import memory_write_dispatcher as mod
    from app.http.celery_app import celery_app
    from app.http.celery_app import celery_app

    fake = _FakeSendTask()
    monkeypatch.setattr(celery_app, "send_task", fake, raising=False)

    mod.MemoryWriteDispatcher.enqueue_user(
        account_id="acc-1",
        query="现在是定时任务的执行时刻",
        ai_response="今天是 2026-11-13 星期五",
        conversation_id="conv-1",
        allow_long_term=False,
        invoke_from="schedule",
    )

    assert fake.calls[0]["invoke_from"] == "schedule"


def test_task_skips_schedule_source_without_conversation_lookup(monkeypatch):
    """schedule 来源整轮跳过（含日记），且不依赖会话行是否仍存在。"""
    from internal.task import memory_write_tasks as task_mod

    class _DB:
        class session:
            @staticmethod
            def get(model, key):
                raise AssertionError("schedule 来源不应再回查会话行")

    import internal.extension.database_extension as db_mod

    monkeypatch.setattr(db_mod, "db", _DB())
    called = {"n": 0}
    monkeypatch.setattr(
        task_mod,
        "_invoke_write",
        lambda **kw: called.__setitem__("n", called["n"] + 1) or {"written": 1},
    )

    out = task_mod._write_memory_impl(
        subject="user",
        account_id="acc-1",
        query="现在是定时任务的执行时刻",
        ai_response="今天是 2026-11-13 星期五",
        conversation_id="conv-1",
        invoke_from="schedule",
    )

    assert out["skipped"] == "schedule_session"
    assert called["n"] == 0


def test_enqueue_admin_passes_agent_and_admin_ids(monkeypatch):
    """管理端：必须带 admin_user_id + agent_id（两级主体隔离）。"""
    from internal.service.memory import memory_write_dispatcher as mod
    from app.http.celery_app import celery_app
    from app.http.celery_app import celery_app

    fake = _FakeSendTask()
    monkeypatch.setattr(
        celery_app, "send_task", fake, raising=False
    )

    mod.MemoryWriteDispatcher.enqueue_admin(
        admin_user_id="admin-1",
        agent_id="agent-1",
        query="记住我偏好简洁",
        ai_response="好的",
        conversation_id="conv-2",
    )

    assert fake.calls == [
        {
            "subject": "admin",
            "admin_user_id": "admin-1",
            "agent_id": "agent-1",
            "query": "记住我偏好简洁",
            "ai_response": "好的",
            "conversation_id": "conv-2",
        }
    ]


def test_enqueue_falls_back_to_local_when_broker_down(monkeypatch):
    """broker 不可用 → 本地执行（绝不让记忆静默丢失），且只走这一条降级路径。"""
    from internal.service.memory import memory_write_dispatcher as mod
    from app.http.celery_app import celery_app
    from internal.task import memory_write_tasks as task_mod

    monkeypatch.setattr(celery_app, "send_task", _FakeSendTask(boom=True), raising=False)

    ran: list[dict] = []
    monkeypatch.setattr(
        mod.MemoryWriteDispatcher, "_run_local", staticmethod(lambda payload: ran.append(payload))
    )

    mod.MemoryWriteDispatcher.enqueue_user(
        account_id="acc-1",
        query="q",
        ai_response="a",
        conversation_id="conv-1",
    )

    assert len(ran) == 1, "broker 故障必须降级本地执行，否则记忆直接丢"
    assert ran[0]["subject"] == "user"
    assert ran[0]["account_id"] == "acc-1"


def test_task_skips_non_chat_conversation(monkeypatch):
    """子会话（任务会话）不写用户长期记忆——校验必须留在任务内（运行期才知道）。"""
    from internal.task import memory_write_tasks as task_mod

    class _Conv:
        session_kind = "task"

    class _DB:
        class session:
            @staticmethod
            def get(model, key):
                return _Conv()

    import internal.extension.database_extension as db_mod

    monkeypatch.setattr(db_mod, "db", _DB())

    called = {"n": 0}
    monkeypatch.setattr(
        task_mod,
        "_invoke_write",
        lambda **kw: called.__setitem__("n", called["n"] + 1) or {"written": 1},
    )

    out = task_mod._write_memory_impl(
        subject="user",
        account_id="acc-1",
        query="q",
        ai_response="a",
        conversation_id="conv-1",
        allow_long_term=True,
    )

    assert out["skipped"] == "non_chat_conversation"
    assert called["n"] == 0


def test_task_writes_for_chat_conversation(monkeypatch):
    """主会话正常写入，返回写入结果。"""
    from internal.task import memory_write_tasks as task_mod

    class _Conv:
        session_kind = "chat"

    class _Acc:
        id = "acc-1"

    class _DB:
        class session:
            @staticmethod
            def get(model, key):
                name = getattr(model, "__name__", "")
                return _Acc() if name == "Account" else _Conv()

    import internal.extension.database_extension as db_mod

    monkeypatch.setattr(db_mod, "db", _DB())

    seen = {}

    def _fake_invoke(**kw):
        seen.update(kw)
        return {"written": 2}

    monkeypatch.setattr(task_mod, "_invoke_write", _fake_invoke)

    out = task_mod._write_memory_impl(
        subject="user",
        account_id="acc-1",
        query="q",
        ai_response="a",
        conversation_id="conv-1",
        allow_long_term=True,
    )

    assert out == {"written": 2}
    assert seen["subject"] == "user"
    assert seen["account"].id == "acc-1"


def test_task_skips_missing_account(monkeypatch):
    """账号已被删 → 跳过（不重试、不报错）。"""
    from internal.task import memory_write_tasks as task_mod

    class _DB:
        class session:
            @staticmethod
            def get(model, key):
                return None

    import internal.extension.database_extension as db_mod

    monkeypatch.setattr(db_mod, "db", _DB())

    out = task_mod._write_memory_impl(
        subject="user",
        account_id="acc-x",
        query="q",
        ai_response="a",
        conversation_id="conv-1",
        allow_long_term=True,
    )

    assert out["skipped"] == "account_missing"


def test_task_rejects_unknown_subject():
    """未知主体直接报错（宁可失败可见，也不写错归属）。"""
    from internal.task import memory_write_tasks as task_mod

    with pytest.raises(ValueError):
        task_mod._write_memory_impl(
            subject="robot",
            query="q",
            ai_response="a",
            conversation_id="conv-1",
            allow_long_term=True,
        )
