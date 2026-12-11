from __future__ import annotations

from types import SimpleNamespace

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


def _account():
    return type("Account", (), {"id": "44444444-4444-4444-4444-444444444444"})()


def _run_status(
    conversation_id: str,
    *,
    status: str = "running",
    preview: str = "主任务",
    started_at: str = "2026-11-19T10:00:00+00:00",
):
    return {
        "conversation_id": conversation_id,
        "status": status,
        "message_id": "55555555-5555-5555-5555-555555555555",
        "answer_preview": preview,
        "started_at": started_at,
        "created_at": started_at,
    }


def test_list_for_account_groups_running_tasks_by_conversation():
    """跨会话聚合：每个会话一条「当前在跑什么」，按开始时间倒序。"""
    conversation_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    conversation_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    runs = {
        "run-a": _run_status(conversation_a, preview="写一篇散文"),
        "run-b": _run_status(
            conversation_b,
            preview="整理报销单",
            started_at="2026-11-19T10:05:00+00:00",
        ),
    }
    service, _ = _build_service([], runs=runs, run_ids=["run-a", "run-b"])

    result = service.list_for_account(_account())

    assert result["running_conversation_count"] == 2
    assert result["running_task_count"] == 2
    assert [item["task"] for item in result["sessions"]] == ["整理报销单", "写一篇散文"]
    assert [item["conversation_id"] for item in result["sessions"]] == [
        conversation_b,
        conversation_a,
    ]
    assert all(item["title"] == "" for item in result["sessions"])


def test_list_for_account_counts_multiple_runs_in_same_conversation():
    conversation_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    runs = {
        "run-1": _run_status(conversation_id, preview="旧任务"),
        "run-2": _run_status(
            conversation_id,
            preview="新任务",
            started_at="2026-11-19T10:09:00+00:00",
        ),
    }
    service, _ = _build_service([], runs=runs, run_ids=["run-1", "run-2"])

    result = service.list_for_account(_account())

    assert result["running_conversation_count"] == 1
    assert result["running_task_count"] == 2
    assert result["sessions"][0]["task"] == "新任务"


def test_list_for_account_ignores_terminal_runs():
    conversation_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    runs = {
        "run-done": _run_status(conversation_id, status="completed"),
        "run-gone": _run_status(conversation_id, status="cancelled"),
    }
    service, _ = _build_service([], runs=runs, run_ids=["run-done", "run-gone"])

    result = service.list_for_account(_account())

    assert result["running_conversation_count"] == 0
    assert result["running_task_count"] == 0
    assert result["sessions"] == []


class _FakeDbRow:
    """仅支持 `_message_finished` 用到的 query(...).filter(...).one_or_none()。"""

    def __init__(self, row):
        self.row = row

    def query(self, *_args, **_kwargs):
        return self

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self.row


class _FakeDbWithSession:
    def __init__(self, row):
        self.session = _FakeDbRow(row)


class _ReapableRuns(_FakeRuns):
    def __init__(self, statuses=None):
        super().__init__(statuses)
        self.finished = []

    def finish(self, run_id, status, error=""):
        self.finished.append((run_id, status, error))


def _reap_service(row, run_status=None):
    from internal.service.running_task_service import RunningTaskService

    runs = _ReapableRuns(
        {
            "run-stale": {
                "conversation_id": "11111111-1111-1111-1111-111111111111",
                "status": "running",
                "message_id": "55555555-5555-5555-5555-555555555555",
            }
        }
    )
    service = RunningTaskService(
        db=_FakeDbWithSession(row),
        redis_client=_FakeRedis(["run-stale"]),
        chat_run_service=runs,
        task_session_service=_FakeTaskSessions(),
        tool_confirmation_service=object(),
    )
    account = type("Account", (), {"id": "44444444-4444-4444-4444-444444444444"})()
    return service, runs, account


def test_active_runs_should_reap_run_whose_message_already_finished():
    """worker 被重启/杀死后 run 停在 running：消息已落答案即收口，不再显示「忙碌」。"""
    service, runs, account = _reap_service(("normal", "已完成的答案", 3.2))

    assert service._active_runs(account) == []
    assert runs.finished == [("run-stale", "completed", "")]


def test_active_runs_should_reap_stopped_message():
    service, runs, account = _reap_service(("stop", "", 0))

    assert service._active_runs(account) == []
    assert runs.finished == [("run-stale", "completed", "")]


def test_active_runs_should_keep_running_run_without_finished_message():
    service, runs, account = _reap_service(("normal", "", 0))

    items = service._active_runs(account)

    assert len(items) == 1
    assert items[0]["id"] == "run-stale"
    assert runs.finished == []


class _FakeRedisWithSet(_FakeRedis):
    """带 set(nx) 的 Redis 桩，用于收口去重锁。"""

    def __init__(self, run_ids=None):
        super().__init__(run_ids)
        self.keys = set()

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return False
        self.keys.add(key)
        return True


class _FakeRunsWithActive(_FakeRuns):
    """可按会话返回活跃 run，用于陈旧判定。"""

    def __init__(self, active_conversation=None):
        super().__init__({})
        self.active_conversation = active_conversation

    def get_active_for_conversation(self, conversation_id):
        if str(conversation_id) == str(self.active_conversation):
            return {"run_id": "r1", "status": "running"}
        return None


class TestTerminalReconciliation:
    """终端任务失联收口（2026-12-10 用户实测：worker 挂掉后终端卡永久「运行中」）。

    症状：任务坞显示「终端 robocopy … 运行中」，AI 已给出最终回答；
    点终止报 `connect ECONNREFUSED 127.0.0.1:8765`，且条目永不清除。
    根因：设备不可达时 `_terminals` 回退到最后已知状态 running，没有终态来源。
    """

    def test_cancel_terminal_succeeds_locally_when_worker_unreachable(self):
        """终止：设备不可达时必须本地收口并返回成功（否则用户永远清不掉）。"""
        from internal.service.running_task_service import RunningTaskService

        service = RunningTaskService(
            db=SimpleNamespace(session=SimpleNamespace()),
            redis_client=_FakeRedisWithSet(),
            chat_run_service=_FakeRunsWithActive(),
            task_session_service=_FakeTaskSessions(),
            tool_confirmation_service=object(),
        )
        closed = []
        service._close_terminal_progress = lambda *a, **kw: closed.append(kw)
        service._worker_action = staticmethod(
            lambda account, purpose, task_id: {"ok": False, "error": "connect ECONNREFUSED 127.0.0.1:8765"}
        )

        result = service.cancel(SimpleNamespace(id="acc"), "11111111-1111-1111-1111-111111111111", "terminal", "task-1")

        assert result["ok"] is True
        assert result["status"] == "cancelled"
        assert "本地" in result["note"]
        assert closed, "必须补写终态进度，否则卡片仍显示运行中"

    def test_cancel_terminal_keeps_worker_error_when_kill_ok(self):
        """终止正常：worker 返回成功时如实返回，不多写收口记录。"""
        from internal.service.running_task_service import RunningTaskService

        service = RunningTaskService(
            db=SimpleNamespace(session=SimpleNamespace()),
            redis_client=_FakeRedisWithSet(),
            chat_run_service=_FakeRunsWithActive(),
            task_session_service=_FakeTaskSessions(),
            tool_confirmation_service=object(),
        )
        closed = []
        service._close_terminal_progress = lambda *a, **kw: closed.append(kw)
        service._worker_action = staticmethod(
            lambda account, purpose, task_id: {"ok": True, "status": "killed"}
        )

        result = service.cancel(SimpleNamespace(id="acc"), "11111111-1111-1111-1111-111111111111", "terminal", "task-1")

        assert result == {"ok": True, "status": "killed"}
        assert closed == []

    def test_terminal_is_stale_when_no_active_run(self):
        """无活跃 run → watcher 已退出，不可能再回投终态 → 判定陈旧。"""
        from internal.service.running_task_service import RunningTaskService

        service = RunningTaskService(
            db=object(),
            redis_client=_FakeRedis(),
            chat_run_service=_FakeRunsWithActive(active_conversation=None),
            task_session_service=_FakeTaskSessions(),
            tool_confirmation_service=object(),
        )
        progress = {"task_id": "t1", "status": "running", "started_at": "2026-12-10T03:29:00+00:00"}
        assert service._terminal_is_stale("11111111-1111-1111-1111-111111111111", progress) is True

    def test_terminal_not_stale_when_run_active_and_fresh(self):
        """有活跃 run 且任务不老 → 设备可能只是短暂抖动，保持运行中。"""
        from datetime import UTC, datetime

        from internal.service.running_task_service import RunningTaskService

        conversation = "11111111-1111-1111-1111-111111111111"
        service = RunningTaskService(
            db=object(),
            redis_client=_FakeRedis(),
            chat_run_service=_FakeRunsWithActive(active_conversation=conversation),
            task_session_service=_FakeTaskSessions(),
            tool_confirmation_service=object(),
        )
        now_iso = datetime.now(UTC).isoformat()
        progress = {"task_id": "t1", "status": "running", "started_at": now_iso}
        assert service._terminal_is_stale(conversation, progress) is False

    def test_terminal_stale_when_run_active_but_too_old(self):
        """有活跃 run 但任务已远超陈旧阈值 → 仍视为失联（避免无限挂着）。"""
        from internal.service.running_task_service import RunningTaskService

        conversation = "11111111-1111-1111-1111-111111111111"
        service = RunningTaskService(
            db=object(),
            redis_client=_FakeRedis(),
            chat_run_service=_FakeRunsWithActive(active_conversation=conversation),
            task_session_service=_FakeTaskSessions(),
            tool_confirmation_service=object(),
        )
        progress = {"task_id": "t1", "status": "running", "started_at": "2020-01-01T00:00:00+00:00"}
        assert service._terminal_is_stale(conversation, progress) is True
