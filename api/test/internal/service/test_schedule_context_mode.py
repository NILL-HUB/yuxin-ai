"""定时任务上下文三模式（isolated / reuse_task / bound）单测。

覆盖：
1. ScheduleTaskService 校验与落库（默认值、非法模式、bound 缺目标、归属/来源校验、
   isolated 清空目标）；
2. create_scheduled_task / update_scheduled_task 工具的入参归一与可读错误；
3. ScheduleExecutionService 的会话解析（reuse 复用/首次写回、bound 降级）、
   共享会话写入保护（锁 + 用户活跃对话让路）、run 记录留痕、答案读取。
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from internal.exception import FailException
from internal.service.schedule_task_service import (
    CONTEXT_MODE_BOUND,
    CONTEXT_MODE_ISOLATED,
    CONTEXT_MODE_REUSE_TASK,
    ScheduleTaskService,
    normalize_context_mode,
)


# ----------------------------------------------------------------------
# 测试替身
# ----------------------------------------------------------------------


class _FakeQuery:
    """最小 query 替身：只支持链式 filter 与 one_or_none() / scalar()。"""

    def __init__(self, result):
        self._result = result
        self.filters = []

    def filter(self, *args, **kwargs):
        self.filters.extend(args)
        return self

    def one_or_none(self):
        return self._result

    def scalar(self):
        return self._result


class _FakeSession:
    def __init__(self, result):
        self._result = result
        self.queried = []

    def query(self, *args):
        self.queried.append(args)
        return _FakeQuery(self._result)


class _FakeDb:
    def __init__(self, result=None):
        self.session = _FakeSession(result)


def _conversation(**kwargs):
    base = dict(
        id=uuid4(),
        created_by=uuid4(),
        is_deleted=False,
        invoke_from="assistant_agent",
        desktop_device_id=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


@pytest.fixture()
def service():
    return ScheduleTaskService(db=None)


# ----------------------------------------------------------------------
# 1. service：校验与落库
# ----------------------------------------------------------------------


class TestValidateContextBinding:
    def test_empty_mode_defaults_to_isolated(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)
        mode, target = service._validate_context_binding(
            account_id=uuid4(), context_mode="", target_conversation_id=None
        )
        assert (mode, target) == (CONTEXT_MODE_ISOLATED, None)

    def test_invalid_mode_raises(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)
        with pytest.raises(FailException):
            service._validate_context_binding(
                account_id=uuid4(), context_mode="forever", target_conversation_id=None
            )

    def test_bound_without_target_raises(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)
        with pytest.raises(FailException):
            service._validate_context_binding(
                account_id=uuid4(),
                context_mode=CONTEXT_MODE_BOUND,
                target_conversation_id=None,
            )

    def test_reuse_task_without_target_is_allowed(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)
        mode, target = service._validate_context_binding(
            account_id=uuid4(),
            context_mode=CONTEXT_MODE_REUSE_TASK,
            target_conversation_id="",
        )
        assert (mode, target) == (CONTEXT_MODE_REUSE_TASK, None)

    def test_isolated_ignores_and_clears_target(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)
        mode, target = service._validate_context_binding(
            account_id=uuid4(),
            context_mode=CONTEXT_MODE_ISOLATED,
            target_conversation_id=str(uuid4()),
        )
        assert (mode, target) == (CONTEXT_MODE_ISOLATED, None)

    def test_target_must_belong_to_account(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)  # 查不到 = 不存在/不属于当前账号
        with pytest.raises(FailException):
            service._validate_context_binding(
                account_id=uuid4(),
                context_mode=CONTEXT_MODE_BOUND,
                target_conversation_id=str(uuid4()),
            )

    def test_target_rejects_deleted_conversation(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(_conversation(is_deleted=True))
        # 归属/删除校验在 SQL 里完成；替身直接返回已删除会话 → 执行侧不信任，
        # 这里通过 invoke_from 校验之外的显式判断兜住（见 _validate_context_binding）
        with pytest.raises(FailException):
            service._validate_context_binding(
                account_id=uuid4(),
                context_mode=CONTEXT_MODE_BOUND,
                target_conversation_id=str(uuid4()),
            )

    def test_target_rejects_other_source_conversation(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(_conversation(invoke_from="web_app"))
        with pytest.raises(FailException):
            service._validate_context_binding(
                account_id=uuid4(),
                context_mode=CONTEXT_MODE_BOUND,
                target_conversation_id=str(uuid4()),
            )

    def test_bound_with_valid_target(self):
        target = _conversation(invoke_from="schedule")
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(target)
        mode, conversation_id = service._validate_context_binding(
            account_id=target.created_by,
            context_mode=CONTEXT_MODE_BOUND,
            target_conversation_id=str(target.id),
        )
        assert mode == CONTEXT_MODE_BOUND
        assert conversation_id == target.id

    def test_admin_task_rejects_shared_context(self):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = _FakeDb(None)
        with pytest.raises(FailException):
            service._validate_context_binding(
                account_id=uuid4(),
                context_mode=CONTEXT_MODE_REUSE_TASK,
                target_conversation_id=None,
                owner_type="admin",
            )


class TestCreateTaskContextMode:
    def test_create_rejects_shared_context_for_app_task(self, monkeypatch):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = None
        with pytest.raises(FailException):
            service.create_task(
                SimpleNamespace(id=uuid4()),
                "应用任务",
                "跑应用",
                "0 0 9 * * *",
                task_type="app_execution",
                context_mode=CONTEXT_MODE_REUSE_TASK,
            )

    def test_create_defaults_to_isolated(self, monkeypatch):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = None
        created = {}

        def fake_create(model, **kwargs):
            created.update(kwargs)
            return SimpleNamespace(**kwargs, id=uuid4())

        monkeypatch.setattr(service, "create", fake_create)
        monkeypatch.setattr(
            service, "_validate_context_binding",
            lambda **kwargs: (CONTEXT_MODE_ISOLATED, None),
        )
        service.create_task(
            SimpleNamespace(id=uuid4()), "日报", "每天汇总新闻", "0 0 9 * * *"
        )
        assert created["context_mode"] == CONTEXT_MODE_ISOLATED
        assert created["target_conversation_id"] is None

    def test_create_persists_bound_target(self, monkeypatch):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = None
        created = {}
        target_id = uuid4()

        def fake_create(model, **kwargs):
            created.update(kwargs)
            return SimpleNamespace(**kwargs, id=uuid4())

        monkeypatch.setattr(service, "create", fake_create)
        monkeypatch.setattr(
            service,
            "_validate_context_binding",
            lambda **kwargs: (CONTEXT_MODE_BOUND, target_id),
        )
        service.create_task(
            SimpleNamespace(id=uuid4()),
            "盯盘",
            "盯着并汇报到这个会话",
            "0 0 9 * * *",
            context_mode=CONTEXT_MODE_BOUND,
            target_conversation_id=str(target_id),
        )
        assert created["context_mode"] == CONTEXT_MODE_BOUND
        assert created["target_conversation_id"] == target_id


class TestUpdateTaskContextMode:
    def _task(self, **kwargs):
        base = dict(
            id=uuid4(),
            account_id=uuid4(),
            context_mode=CONTEXT_MODE_ISOLATED,
            target_conversation_id=None,
            trigger_type="cron",
            cron_expression="0 0 9 * * *",
            interval_config={},
            run_at=None,
        )
        base.update(kwargs)
        return SimpleNamespace(**base)

    def _service_with_task(self, monkeypatch, task):
        service = ScheduleTaskService.__new__(ScheduleTaskService)
        service.db = None
        monkeypatch.setattr(service, "get_task", lambda *a, **kw: task)
        updated = {}
        monkeypatch.setattr(
            service, "update", lambda model, **kw: updated.update(kw) or model
        )
        return service, updated

    def test_update_isolated_clears_target(self, monkeypatch):
        target_id = uuid4()
        task = self._task(
            context_mode=CONTEXT_MODE_BOUND, target_conversation_id=target_id
        )
        service, updated = self._service_with_task(monkeypatch, task)
        service.update_task(
            task.id, SimpleNamespace(id=task.account_id), context_mode=CONTEXT_MODE_ISOLATED
        )
        assert updated["context_mode"] == CONTEXT_MODE_ISOLATED
        assert updated["target_conversation_id"] is None

    def test_update_bound_requires_target(self, monkeypatch):
        task = self._task()
        service, _ = self._service_with_task(monkeypatch, task)
        with pytest.raises(FailException):
            service.update_task(
                task.id, SimpleNamespace(id=task.account_id), context_mode=CONTEXT_MODE_BOUND
            )

    def test_update_target_only_on_isolated_task_raises(self, monkeypatch):
        task = self._task()
        service, _ = self._service_with_task(monkeypatch, task)
        with pytest.raises(FailException):
            service.update_task(
                task.id,
                SimpleNamespace(id=task.account_id),
                target_conversation_id=str(uuid4()),
            )

    def test_update_rejects_shared_context_for_app_task(self, monkeypatch):
        task = self._task(task_type="app_execution")
        service, _ = self._service_with_task(monkeypatch, task)
        with pytest.raises(FailException):
            service.update_task(
                task.id,
                SimpleNamespace(id=task.account_id),
                context_mode=CONTEXT_MODE_REUSE_TASK,
            )


class TestNormalizeContextMode:
    def test_known_modes_pass_through(self):
        assert normalize_context_mode("bound") == CONTEXT_MODE_BOUND
        assert normalize_context_mode(" REUSE_TASK ") == CONTEXT_MODE_REUSE_TASK

    def test_unknown_falls_back_to_isolated(self):
        assert normalize_context_mode("whatever") == CONTEXT_MODE_ISOLATED
        assert normalize_context_mode(None) == CONTEXT_MODE_ISOLATED


# ----------------------------------------------------------------------
# 2. 工具：入参归一与可读错误
# ----------------------------------------------------------------------


def _create_tool(monkeypatch, *, conversation_id=""):
    from internal.core.tools.builtin_tools.providers.schedule_tool import (
        schedule_task as mod,
    )

    account = SimpleNamespace(id=uuid4())
    captured: dict = {}

    def fake_create(account_arg, name, prompt, cron_expression, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            id="task-1",
            name=name,
            trigger_type=kwargs.get("trigger_type", "cron"),
            cron_expression=cron_expression,
            cron_humanized="每天 09:00",
            next_run_at="2026-11-25 01:00:00",
            target_conversation_id=kwargs.get("target_conversation_id"),
        )

    service = SimpleNamespace(create_task=fake_create)
    monkeypatch.setattr(mod, "_load_account", lambda _id: account)
    monkeypatch.setattr(mod, "_load_schedule_task_service", lambda: service)
    tool = mod.create_scheduled_task(
        account_id=str(account.id), conversation_id=conversation_id
    )
    return tool, captured


class TestCreateToolContextMode:
    def test_invalid_mode_falls_back_to_isolated_with_warning(self, monkeypatch):
        import json

        tool, captured = _create_tool(monkeypatch)
        payload = json.loads(
            tool._run(
                prompt="每天汇报新闻",
                cron_expression="0 0 9 * * *",
                context_mode="forever",
            )
        )
        assert payload["ok"] is True
        assert payload["context_mode"] == CONTEXT_MODE_ISOLATED
        assert "warning" in payload
        assert captured["context_mode"] == CONTEXT_MODE_ISOLATED

    def test_bound_defaults_to_current_conversation(self, monkeypatch):
        import json

        conversation_id = str(uuid4())
        tool, captured = _create_tool(monkeypatch, conversation_id=conversation_id)
        payload = json.loads(
            tool._run(
                prompt="就在这个会话里继续盯着",
                cron_expression="0 0 9 * * *",
                context_mode="bound",
            )
        )
        assert payload["ok"] is True
        assert captured["context_mode"] == CONTEXT_MODE_BOUND
        assert captured["target_conversation_id"] == conversation_id

    def test_bound_without_any_target_returns_readable_error(self, monkeypatch):
        import json

        tool, captured = _create_tool(monkeypatch)
        payload = json.loads(
            tool._run(prompt="盯盘", cron_expression="0 0 9 * * *", context_mode="bound")
        )
        assert payload["ok"] is False
        assert "target_conversation_id" in payload["error"]
        assert captured == {}

    def test_target_with_isolated_is_rejected(self, monkeypatch):
        import json

        tool, _ = _create_tool(monkeypatch)
        payload = json.loads(
            tool._run(
                prompt="日报",
                cron_expression="0 0 9 * * *",
                target_conversation_id=str(uuid4()),
            )
        )
        assert payload["ok"] is False
        assert "context_mode" in payload["error"]

    def test_reuse_task_passes_through_without_target(self, monkeypatch):
        import json

        tool, captured = _create_tool(monkeypatch)
        payload = json.loads(
            tool._run(
                prompt="持续巡检服务器",
                cron_expression="0 0 * * * *",
                context_mode="reuse_task",
            )
        )
        assert payload["ok"] is True
        assert captured["context_mode"] == CONTEXT_MODE_REUSE_TASK
        assert captured["target_conversation_id"] is None


class TestUpdateToolContextMode:
    def _tool(self, monkeypatch):
        from internal.core.tools.builtin_tools.providers.schedule_tool import (
            schedule_task as mod,
        )

        account = SimpleNamespace(id=uuid4())
        task = SimpleNamespace(
            name="旧任务",
            prompt="p",
            cron_expression="0 0 9 * * *",
            cron_humanized="每天 09:00",
            enabled=True,
            context_mode=CONTEXT_MODE_REUSE_TASK,
            target_conversation_id=uuid4(),
            next_run_at=None,
        )
        captured: dict = {}

        def fake_update(task_id, account_arg, **kwargs):
            captured.update(kwargs)
            merged = dict(vars(task))
            merged.update(kwargs)
            return SimpleNamespace(**merged)

        service = SimpleNamespace(
            get_task=lambda *a, **kw: task, update_task=fake_update
        )
        monkeypatch.setattr(mod, "_load_account", lambda _id: account)
        monkeypatch.setattr(mod, "_load_schedule_task_service", lambda: service)
        monkeypatch.setattr(
            "internal.service.agent_undo_service.register_best_effort",
            lambda *a, **kw: None,
        )
        tool = mod.update_scheduled_task(
            account_id=str(account.id), conversation_id=str(uuid4())
        )
        return tool, captured, account, task

    def test_invalid_mode_returns_error(self, monkeypatch):
        import json

        tool, captured, _, task = self._tool(monkeypatch)
        payload = json.loads(
            tool._run(task_id=str(uuid4()), context_mode="forever")
        )
        assert payload["ok"] is False
        assert "context_mode" not in captured

    def test_bound_mode_defaults_to_current_conversation(self, monkeypatch):
        import json

        tool, captured, _, task = self._tool(monkeypatch)
        payload = json.loads(
            tool._run(task_id=str(uuid4()), context_mode="bound")
        )
        assert payload["ok"] is True
        assert captured["context_mode"] == CONTEXT_MODE_BOUND
        assert captured["target_conversation_id"] == tool.conversation_id


# ----------------------------------------------------------------------
# 3. 执行：会话解析 / 共享保护 / run 留痕 / 答案读取
# ----------------------------------------------------------------------


def _execution_service():
    from internal.service.schedule_execution_service import ScheduleExecutionService

    service = ScheduleExecutionService.__new__(ScheduleExecutionService)
    service.db = None
    service.redis_client = MagicMock()
    return service


def _task(**kwargs):
    base = dict(
        id=uuid4(),
        account_id=uuid4(),
        prompt="巡检服务器",
        trigger_type="cron",
        context_mode=CONTEXT_MODE_ISOLATED,
        target_conversation_id=None,
        desktop_device_id=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


class TestResolveContextConversation:
    def test_isolated_creates_new_conversation(self, monkeypatch):
        service = _execution_service()
        created = _conversation(invoke_from="schedule")
        monkeypatch.setattr(
            service, "_create_schedule_conversation", lambda *a: created
        )
        task = _task()
        mode, conversation, degraded = service._resolve_context_conversation(
            SimpleNamespace(id=task.account_id), task
        )
        assert (mode, conversation, degraded) == (
            CONTEXT_MODE_ISOLATED,
            created,
            "",
        )

    def test_reuse_task_reuses_existing_conversation(self, monkeypatch):
        service = _execution_service()
        existing = _conversation(invoke_from="schedule")
        monkeypatch.setattr(
            service, "_load_target_conversation", lambda *a: existing
        )
        monkeypatch.setattr(
            service,
            "_create_schedule_conversation",
            lambda *a: pytest.fail("reuse_task 不应新建会话"),
        )
        writes = []
        monkeypatch.setattr(
            service, "update", lambda model, **kw: writes.append(kw) or model
        )
        task = _task(
            context_mode=CONTEXT_MODE_REUSE_TASK,
            target_conversation_id=existing.id,
        )
        mode, conversation, degraded = service._resolve_context_conversation(
            SimpleNamespace(id=task.account_id), task
        )
        assert (mode, conversation, degraded) == (
            CONTEXT_MODE_REUSE_TASK,
            existing,
            "",
        )
        # 设备一致时不做多余写库
        assert writes == []

    def test_reuse_task_first_run_writes_back_new_conversation(self, monkeypatch):
        service = _execution_service()
        created = _conversation(invoke_from="schedule")
        monkeypatch.setattr(service, "_load_target_conversation", lambda *a: None)
        monkeypatch.setattr(
            service, "_create_schedule_conversation", lambda *a: created
        )
        writes = []
        monkeypatch.setattr(
            service, "update", lambda model, **kw: writes.append(kw) or model
        )
        task = _task(context_mode=CONTEXT_MODE_REUSE_TASK)
        mode, conversation, degraded = service._resolve_context_conversation(
            SimpleNamespace(id=task.account_id), task
        )
        assert (mode, conversation, degraded) == (
            CONTEXT_MODE_REUSE_TASK,
            created,
            "",
        )
        assert writes and writes[0]["target_conversation_id"] == created.id

    def test_bound_missing_target_degrades_with_note(self, monkeypatch):
        service = _execution_service()
        created = _conversation(invoke_from="schedule")
        monkeypatch.setattr(service, "_load_target_conversation", lambda *a: None)
        monkeypatch.setattr(
            service, "_create_schedule_conversation", lambda *a: created
        )
        task = _task(
            context_mode=CONTEXT_MODE_BOUND, target_conversation_id=uuid4()
        )
        mode, conversation, degraded = service._resolve_context_conversation(
            SimpleNamespace(id=task.account_id), task
        )
        assert mode == CONTEXT_MODE_BOUND
        assert conversation is created
        assert degraded == "target_conversation_missing"

    def test_bound_with_target_uses_it(self, monkeypatch):
        service = _execution_service()
        existing = _conversation(invoke_from="assistant_agent")
        monkeypatch.setattr(
            service, "_load_target_conversation", lambda *a: existing
        )
        task = _task(
            context_mode=CONTEXT_MODE_BOUND, target_conversation_id=existing.id
        )
        mode, conversation, degraded = service._resolve_context_conversation(
            SimpleNamespace(id=task.account_id), task
        )
        assert (mode, conversation, degraded) == (
            CONTEXT_MODE_BOUND,
            existing,
            "",
        )


class TestSharedConversationGuard:
    def test_lock_unavailable_returns_reason(self):
        service = _execution_service()
        service.redis_client.set.return_value = None
        token, reason = service._guard_shared_conversation(_conversation())
        assert (token, reason) == (None, "conversation_locked")

    def test_active_user_run_releases_lock_and_degrades(self, monkeypatch):
        service = _execution_service()
        service.redis_client.set.return_value = True
        monkeypatch.setattr(
            service, "_conversation_has_active_user_run", lambda _cid: True
        )
        released = []
        monkeypatch.setattr(
            service,
            "_release_lock",
            staticmethod(lambda redis_client, key, token: released.append(key)),
        )
        token, reason = service._guard_shared_conversation(_conversation())
        assert (token, reason) == (None, "conversation_busy")
        assert len(released) == 1

    def test_idle_conversation_acquires_lock(self, monkeypatch):
        service = _execution_service()
        service.redis_client.set.return_value = True
        monkeypatch.setattr(
            service, "_conversation_has_active_user_run", lambda _cid: False
        )
        token, reason = service._guard_shared_conversation(_conversation())
        assert reason == ""
        assert token


class TestNoteContextRun:
    def test_records_mode_and_conversation(self):
        service = _execution_service()
        run = SimpleNamespace(result_data={})
        conversation = _conversation()
        updated = {}
        service.update = lambda model, **kw: updated.update(kw) or model
        service._note_context_run(run, CONTEXT_MODE_REUSE_TASK, conversation, "")
        data = updated["result_data"]
        assert data["context_mode"] == CONTEXT_MODE_REUSE_TASK
        assert data["conversation_id"] == str(conversation.id)
        assert "context_degraded" not in data

    def test_records_degradation_note(self):
        service = _execution_service()
        run = SimpleNamespace(result_data={})
        conversation = _conversation()
        updated = {}
        service.update = lambda model, **kw: updated.update(kw) or model
        service._note_context_run(
            run, CONTEXT_MODE_BOUND, conversation, "target_conversation_missing"
        )
        data = updated["result_data"]
        assert data["context_degraded"] == "target_conversation_missing"
        assert data["context_note"]


class _AnswerQuery:
    """答案读取用的 query 替身：每次 first() 依次返回预设值。"""

    def __init__(self, results):
        self._results = list(results)

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._results.pop(0)


class TestRestoreActiveConversationPointer:
    def _service(self, pointer_value):
        service = _execution_service()
        service.db = SimpleNamespace(session=_FakeSession(pointer_value))
        return service

    def test_restores_when_pointer_still_points_to_used_conversation(self):
        used = uuid4()
        original = uuid4()
        service = self._service(used)
        updated = []
        service.update = lambda model, **kw: updated.append(kw) or model
        service._restore_active_conversation_pointer(
            SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=used), original, used
        )
        assert updated and updated[0]["assistant_agent_conversation_id"] == original

    def test_skips_when_user_switched_conversation(self):
        used = uuid4()
        other = uuid4()
        service = self._service(other)
        updated = []
        service.update = lambda model, **kw: updated.append(kw) or model
        service._restore_active_conversation_pointer(
            SimpleNamespace(id=uuid4()), uuid4(), used
        )
        assert updated == []

    def test_skips_when_pointer_cleared(self):
        service = self._service(None)
        updated = []
        service.update = lambda model, **kw: updated.append(kw) or model
        service._restore_active_conversation_pointer(
            SimpleNamespace(id=uuid4()), uuid4(), uuid4()
        )
        assert updated == []


class TestSyncReuseConversationDevice:
    def test_updates_device_when_task_device_changed(self):
        service = _execution_service()
        conversation = _conversation(desktop_device_id="old-device")
        updated = []
        service.update = lambda model, **kw: updated.append(kw) or model
        service._sync_reuse_conversation_device(
            conversation, _task(desktop_device_id="new-device")
        )
        assert updated == [{"desktop_device_id": "new-device"}]

    def test_no_write_when_device_matches(self):
        service = _execution_service()
        conversation = _conversation(desktop_device_id=None)
        updated = []
        service.update = lambda model, **kw: updated.append(kw) or model
        service._sync_reuse_conversation_device(conversation, _task(desktop_device_id=None))
        assert updated == []


class TestReadScheduleAnswer:
    def test_prefers_message_with_same_query(self):
        service = _execution_service()
        expected = SimpleNamespace(answer="定时巡检结果")
        service.db = SimpleNamespace(
            session=SimpleNamespace(query=lambda *a: _AnswerQuery([expected]))
        )
        answer = service._read_schedule_answer(
            uuid4(), "query-text", started_at=datetime.now(UTC).replace(tzinfo=None)
        )
        assert answer == "定时巡检结果"

    def test_falls_back_to_latest_after_start(self):
        service = _execution_service()
        fallback = SimpleNamespace(answer="兜底答案")
        service.db = SimpleNamespace(
            session=SimpleNamespace(query=lambda *a: _AnswerQuery([None, fallback]))
        )
        answer = service._read_schedule_answer(
            uuid4(), "query-text", started_at=datetime.now(UTC).replace(tzinfo=None)
        )
        assert answer == "兜底答案"

    def test_returns_empty_when_no_message(self):
        service = _execution_service()
        service.db = SimpleNamespace(
            session=SimpleNamespace(query=lambda *a: _AnswerQuery([None, None]))
        )
        answer = service._read_schedule_answer(
            uuid4(), "query-text", started_at=datetime.now(UTC).replace(tzinfo=None)
        )
        assert answer == ""
