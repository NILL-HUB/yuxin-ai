from __future__ import annotations

from internal.service.running_task_service import (
    _timestamp,
    is_scope_paused,
    set_scope_paused,
)


def test_timestamp_should_parse_iso_and_fallback_to_zero():
    assert _timestamp("2026-11-04T00:00:00+00:00") > 0
    assert _timestamp("") == 0
    assert _timestamp("not-a-time") == 0
    assert _timestamp(None) == 0


def test_pause_scope_should_be_false_for_empty_scope():
    assert is_scope_paused("") is False
    assert set_scope_paused("", True) is False


class _FakeRedis:
    def __init__(self, run_ids=None):
        self.run_ids = list(run_ids or [])

    def zrange(self, *_args, **_kwargs):
        return [uid.encode() for uid in self.run_ids]


class _FakeRuns:
    def __init__(self, statuses=None):
        self.statuses = dict(statuses or {})

    def get_for_account(self, run_id, _account_id):
        return self.statuses.get(run_id)


class _FakeTaskSessions:
    def __init__(self, tasks=None):
        self.tasks = list(tasks or [])
        self.cancelled = []
        self.failed = []

    def list_tasks(self, _root_id, _parent_id=None):
        return list(self.tasks)

    def mark_cancelled(self, root, parent, task_key, reason=""):
        self.cancelled.append((str(root), str(parent), task_key, reason))

    def mark_failed(self, root, parent, task_key, reason=""):
        self.failed.append((str(root), str(parent), task_key, reason))


def _build_service(tasks, runs=None, run_ids=None):
    from internal.service.running_task_service import RunningTaskService

    task_sessions = _FakeTaskSessions(tasks)
    return (
        RunningTaskService(
            db=object(),
            redis_client=_FakeRedis(run_ids),
            chat_run_service=_FakeRuns(runs),
            task_session_service=task_sessions,
            tool_confirmation_service=object(),
        ),
        task_sessions,
    )


def _task(status="running", *, task_id="t1", parent="11111111-1111-1111-1111-111111111111"):
    return {
        "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "task_id": task_id,
        "parent_message_id": parent,
        "agent_name": "截取 wikipedia.org 并总结",
        "status": status,
        "summary": "",
        "result_payload": {"answer": "这是子代理结果"},
        "child_conversation_id": "22222222-2222-2222-2222-222222222222",
        "created_at": "2026-11-14T12:25:50+00:00",
        "ended_at": "2026-11-14T12:30:00+00:00",
    }


def test_subtasks_should_use_parent_message_id_and_keep_terminal_items():
    """父子关系必须取 parent_message_id；终态子代理保留在坞里（可回看）。"""
    service, _ = _build_service([_task("completed")])

    items = service._subtasks("33333333-3333-3333-3333-333333333333")

    assert len(items) == 1
    item = items[0]
    assert item["status"] == "completed"
    assert item["message_id"] == "11111111-1111-1111-1111-111111111111"
    assert item["cancellable"] is False
    assert item["detail"]["result_preview"] == "这是子代理结果"
    assert item["detail"]["child_conversation_id"] == (
        "22222222-2222-2222-2222-222222222222"
    )


def test_cancel_subtask_only_cancels_that_task(monkeypatch):
    """终止子代理只取消该任务（ZCode TaskStop 语义），不终止主 turn/其它子代理。"""
    service, task_sessions = _build_service([_task("running")])
    requested = []
    stopped = []
    monkeypatch.setattr(
        "internal.service.subtask_registry_service.SubtaskRegistryService.request_task_cancel",
        lambda self, parent, task_key: requested.append((parent, task_key)) or True,
    )
    monkeypatch.setattr(
        "internal.service.running_task_service.AssistantAgentService.stop_chat",
        classmethod(lambda cls, task_id, account: stopped.append(str(task_id))),
    )

    result = service.cancel(
        type("Account", (), {"id": "44444444-4444-4444-4444-444444444444"})(),
        "33333333-3333-3333-3333-333333333333",
        "subtask",
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    )

    assert result["ok"] is True
    assert result["status"] == "cancelled"
    assert stopped == []  # 不调用 stop_chat：不能误杀整轮
    assert requested == [("11111111-1111-1111-1111-111111111111", "t1")]
    assert task_sessions.cancelled
    assert task_sessions.cancelled[0][2] == "t1"


def test_suspend_subtask_without_active_run_converges_instead_of_fake_pause():
    """owner 已结束时挂起只会制造假暂停：应收敛为终态并明确报错。"""
    service, task_sessions = _build_service([_task("running")], runs={}, run_ids=[])

    result = service.suspend(
        type("Account", (), {"id": "44444444-4444-4444-4444-444444444444"})(),
        "33333333-3333-3333-3333-333333333333",
        "subtask",
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    )

    assert result["ok"] is False
    assert "已结束" in result["error"]
    assert task_sessions.failed
    assert task_sessions.failed[0][2] == "t1"
