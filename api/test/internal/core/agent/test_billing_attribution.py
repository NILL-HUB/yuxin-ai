"""计费归因矩阵与上下文传播回归测试（2026-12-18 计费口径）。

覆盖：
1. 用户触发（user_delegated）+ billable=true：扣用户并挂到活动/消息；
2. 平台触发（platform）：即使显式传了账号也绝不扣用户，只写平台成本事件；
3. billable=false：不扣用户，写平台成本事件；
4. propagate_context：线程池/线程内上下文不丢失；
5. 记忆写入 worker 恢复 user_delegated 上下文（保证会话后派生记忆由用户承担）；
6. Digest 失效派发携带归因 kwargs。
"""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4


class _FakeSession:
    def __init__(self):
        self.events = []
        self.commits = 0

    def add(self, event):
        self.events.append(event)

    def commit(self):
        self.commits += 1


class _FakeCreditService:
    def __init__(self, session=None):
        self.session = session or _FakeSession()
        self.consume_calls = []

    def consume_for_feature(self, account_id, feature_key, token_count, **kwargs):
        self.consume_calls.append(
            {
                "account_id": account_id,
                "feature_key": feature_key,
                "token_count": token_count,
                **kwargs,
            }
        )
        return {"amount": 2}


def _patch_env(monkeypatch, *, billable=True, estimation=(5, 3, "provider_usage")):
    from internal.core.agent import usage_utils as uu
    from internal.service import credit_service as credit_module
    from internal.service import resource_billing_service as rbs

    monkeypatch.setattr(uu, "_estimate_feature_pricing", lambda *_a, **_k: estimation)
    monkeypatch.setattr(rbs, "feature_billable", lambda _key: billable)
    monkeypatch.setattr(credit_module, "CreditService", _FakeCreditService)


def test_user_delegated_charge_attributes_to_activity_and_account(monkeypatch):
    from internal.core.agent import usage_utils as uu
    from internal.service.model_failover_context import model_failover_scope

    _patch_env(monkeypatch, billable=True)
    account_id = uuid4()
    activity_id = str(uuid4())
    credit = _FakeCreditService()
    with model_failover_scope(
        account_id=account_id,
        activity_kind="schedule_run",
        activity_id=activity_id,
        trigger_kind="user_delegated",
    ):
        ok = uu.charge_for_feature(credit, None, "conductor", 15, model_id="glm-5")
    assert ok is True
    call = credit.consume_calls[0]
    assert call["account_id"] == account_id
    event = credit.session.events[0]
    assert str(event.task_id) == activity_id
    assert event.source_type == "conductor"
    assert event.actual_credits == 2
    assert event.account_id == account_id


def test_user_charge_with_context_account_attributes_message(monkeypatch):
    from internal.core.agent import usage_utils as uu
    from internal.service.model_failover_context import model_failover_scope

    _patch_env(monkeypatch, billable=True)
    account_id = uuid4()
    message_id = str(uuid4())
    credit = _FakeCreditService()
    with model_failover_scope(
        account_id=account_id,
        message_id=message_id,
        trigger_kind="user_turn",
    ):
        ok = uu.charge_for_feature(credit, None, "conductor", 15, model_id="glm-5")
    assert ok is True
    assert credit.consume_calls[0]["account_id"] == account_id
    assert str(credit.consume_calls[0]["message_id"]) == message_id
    event = credit.session.events[0]
    assert str(event.task_id) == message_id
    assert event.account_id == account_id


def test_platform_trigger_never_charges_user_but_records_platform_cost(monkeypatch):
    from internal.core.agent import usage_utils as uu
    from internal.extension import database_extension
    from internal.service.model_failover_context import model_failover_scope

    _patch_env(monkeypatch, billable=True, estimation=(7, 4, "provider_usage"))
    platform_session = _FakeSession()
    monkeypatch.setattr(
        database_extension,
        "db",
        SimpleNamespace(session=platform_session),
    )
    account_id = uuid4()
    message_id = str(uuid4())
    with model_failover_scope(
        account_id=account_id,
        message_id=message_id,
        trigger_kind="platform",
        activity_kind="admin_agent_run",
        activity_id="run-1",
    ):
        ok = uu.charge_for_feature(
            None,
            account_id,
            "admin_agent",
            12,
            model_id="glm-5",
            input_tokens=8,
            output_tokens=4,
        )
    assert ok is False
    assert platform_session.events, "平台触发也必须写平台成本事件"
    event = platform_session.events[0]
    assert event.account_id is None
    assert event.actual_credits == 0
    assert event.estimated_credits == 7
    assert event.cost_credits == 4
    assert event.is_estimated is True
    assert str(event.task_id) == message_id
    assert event.source_type == "admin_agent"


def test_non_billable_feature_records_platform_cost(monkeypatch):
    from internal.core.agent import usage_utils as uu
    from internal.extension import database_extension
    from internal.service.model_failover_context import model_failover_scope

    _patch_env(monkeypatch, billable=False)
    platform_session = _FakeSession()
    monkeypatch.setattr(database_extension, "db", SimpleNamespace(session=platform_session))
    with model_failover_scope(account_id=uuid4(), trigger_kind="user_turn"):
        ok = uu.charge_for_feature(None, uuid4(), "quality_attribution", 10)
    assert ok is False
    event = platform_session.events[0]
    assert event.account_id is None
    assert event.actual_credits == 0


def test_propagate_context_carries_billing_scope_to_thread():
    from internal.service.model_failover_context import (
        get_model_failover_context,
        model_failover_scope,
        propagate_context,
    )

    account_id = uuid4()
    message_id = str(uuid4())

    def _read():
        ctx = get_model_failover_context()
        return (ctx.account_id, ctx.message_id, ctx.trigger_kind, ctx.activity_id)

    with model_failover_scope(
        account_id=account_id,
        message_id=message_id,
        trigger_kind="user_delegated",
        activity_kind="proactive_feed",
        activity_id="feed-1",
    ):
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(propagate_context(_read)).result()
    assert result == (account_id, message_id, "user_delegated", "feed-1")


def test_memory_write_worker_restores_user_delegated_scope(monkeypatch):
    from internal.extension import database_extension
    from internal.model.account import Account
    from internal.service.model_failover_context import get_model_failover_context
    from internal.task import memory_write_tasks as tasks

    account_id = uuid4()
    conversation_id = str(uuid4())
    message_id = str(uuid4())
    fake_account = SimpleNamespace(id=account_id)
    fake_conversation = SimpleNamespace(session_kind="chat")

    monkeypatch.setattr(
        database_extension,
        "db",
        SimpleNamespace(
            session=SimpleNamespace(
                get=lambda model, _id: fake_account if model is Account else fake_conversation
            )
        ),
    )
    captured = {}

    def _fake_invoke(**kwargs):
        captured["ctx"] = get_model_failover_context()
        return {"ok": True}

    monkeypatch.setattr(tasks, "_invoke_write", _fake_invoke)
    monkeypatch.setattr(tasks, "_maybe_trigger_emergence", lambda **_kwargs: None)

    result = tasks._write_memory_impl(
        subject="user",
        account_id=str(account_id),
        conversation_id=conversation_id,
        message_id=message_id,
        query="我午饭花了 30 元",
        ai_response="好的，记下了。",
    )
    assert result == {"ok": True}
    ctx = captured["ctx"]
    assert ctx is not None
    assert ctx.account_id == account_id
    assert ctx.message_id == message_id
    assert ctx.conversation_id == conversation_id
    assert ctx.trigger_kind == "user_delegated"
    assert ctx.activity_kind == "conversation_memory"
    assert ctx.activity_id == message_id


def test_admin_memory_write_worker_uses_platform_trigger(monkeypatch):
    from internal.extension import database_extension
    from internal.service.model_failover_context import get_model_failover_context
    from internal.task import memory_write_tasks as tasks

    fake_conversation = SimpleNamespace(session_kind="chat")
    monkeypatch.setattr(
        database_extension,
        "db",
        SimpleNamespace(session=SimpleNamespace(get=lambda _model, _id: fake_conversation)),
    )
    captured = {}

    def _fake_invoke(**kwargs):
        captured["ctx"] = get_model_failover_context()
        return {"ok": True}

    monkeypatch.setattr(tasks, "_invoke_write", _fake_invoke)
    result = tasks._write_memory_impl(
        subject="admin",
        admin_user_id=str(uuid4()),
        conversation_id=str(uuid4()),
        query="检查审批队列",
        ai_response="已检查。",
    )
    assert result == {"ok": True}
    ctx = captured["ctx"]
    assert ctx is not None
    assert ctx.trigger_kind == "platform"
    assert ctx.account_id is None
    assert ctx.activity_kind == "admin_conversation_memory"


def test_digest_invalidate_passes_billing_attribution_to_task(monkeypatch):
    from unittest.mock import patch

    from internal.service.memory.digest_manager import DigestManager
    from internal.service.model_failover_context import model_failover_scope

    class _Redis:
        def __init__(self):
            self.store = {}

        def delete(self, key):
            self.store.pop(key, None)

        def set(self, key, value, nx=False, ex=30):
            if nx and key in self.store:
                return False
            self.store[key] = value
            return True

    manager = DigestManager(redis_client=_Redis())
    account_id = uuid4()
    message_id = str(uuid4())
    with model_failover_scope(
        account_id=account_id,
        message_id=message_id,
        invoke_from="memory_write",
        trigger_kind="user_delegated",
        activity_kind="conversation_memory",
        activity_id=message_id,
    ), patch("app.http.celery_app.celery_app.send_task") as send:
        manager.invalidate(str(account_id))
    send.assert_called_once()
    kwargs = send.call_args.kwargs
    assert kwargs["args"] == [str(account_id)]
    attribution = kwargs["kwargs"]
    assert attribution["account_id"] == account_id
    assert attribution["message_id"] == message_id
    assert attribution["trigger_kind"] == "user_delegated"
    assert attribution["activity_kind"] == "conversation_memory"
