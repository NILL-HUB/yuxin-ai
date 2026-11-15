"""后台任务完成唤醒 / 续跑 / 消息排队。"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.background_task_wake_service import BackgroundTaskWakeService


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return list(self._rows)

    def one_or_none(self):
        return self._rows[0] if self._rows else None


class _FakeSession:
    def __init__(self, *, tasks=None, conversation=None, parent_answer=""):
        self._tasks = list(tasks or [])
        self._conversation = conversation
        self._parent_answer = parent_answer
        self.committed = 0

    def query(self, model, *_args, **_kwargs):
        name = getattr(model, "__name__", "")
        if name == "TaskSession":
            return _FakeQuery(self._tasks)
        if name == "Conversation":
            return _FakeQuery([self._conversation] if self._conversation else [])
        if name == "Message":
            return _FakeQuery(
                [SimpleNamespace(answer=self._parent_answer)] if self._parent_answer else []
            )
        return _FakeQuery([])

    def add(self, _obj):
        return None

    def commit(self):
        self.committed += 1

    def rollback(self):
        return None


class _FakeDb:
    def __init__(self, session):
        self.session = session


class _FakeRedis:
    def __init__(self, active=None):
        self.active = list(active or [])
        self.values = {}

    def zrange(self, *_args, **_kwargs):
        return [item.encode() for item in self.active]

    def set(self, key, value, **_kwargs):
        if key in self.values:
            return None
        self.values[key] = value
        return True

    def setex(self, key, _ttl, value):
        self.values[key] = value
        return True

    def zadd(self, *_args, **_kwargs):
        return 1


def _task(status="completed", **overrides):
    task = SimpleNamespace(
        id=uuid4(),
        task_id="t1",
        parent_message_id=uuid4(),
        root_conversation_id=uuid4(),
        agent_name="查资料",
        summary="原任务说明",
        status=status,
        result_payload={"answer": "子任务结果"},
        child_conversation_id=uuid4(),
    )
    for key, value in overrides.items():
        setattr(task, key, value)
    return task


def _service(tasks, *, conversation=None, active=None, parent_answer=""):
    return BackgroundTaskWakeService(
        db=_FakeDb(
            _FakeSession(
                tasks=tasks, conversation=conversation, parent_answer=parent_answer
            )
        ),
        redis_client=_FakeRedis(active=active),
    )


def test_maybe_wake_skips_when_parent_already_answered(monkeypatch):
    """正常完成的父回复已经聚合了子任务结果：不能再冒出一条「后台任务完成」空回复。"""
    task = _task()
    conversation = SimpleNamespace(id=uuid4(), created_by=uuid4())
    service = _service(
        [task], conversation=conversation, parent_answer="已经给用户的完整答复"
    )
    monkeypatch.setattr(service, "_is_parent_active", lambda *_args: False)
    dispatched = []
    monkeypatch.setattr(
        service, "_dispatch_run", lambda **kwargs: dispatched.append(kwargs) or "run-x"
    )

    assert not service.maybe_wake(
        conversation_id=str(conversation.id),
        parent_message_id=str(task.parent_message_id),
    )
    assert dispatched == []
    assert task.result_payload["notified"] is True


def test_maybe_wake_dispatches_and_marks_notified(monkeypatch):
    task = _task()
    conversation = SimpleNamespace(id=uuid4(), created_by=uuid4())
    service = _service([task], conversation=conversation)
    monkeypatch.setattr(service, "_is_parent_active", lambda *_args: False)
    captured = {}
    monkeypatch.setattr(
        service, "_dispatch_run", lambda **kwargs: captured.update(kwargs) or "run-1"
    )

    assert service.maybe_wake(
        conversation_id=str(conversation.id),
        parent_message_id=str(task.parent_message_id),
    )
    assert "子任务结果" in captured["text"]
    assert task.result_payload["notified"] is True
    assert task.result_payload["wake_run_id"] == "run-1"


def test_maybe_wake_skips_when_parent_still_active(monkeypatch):
    task = _task()
    conversation = SimpleNamespace(id=uuid4(), created_by=uuid4())
    service = _service([task], conversation=conversation)
    monkeypatch.setattr(service, "_is_parent_active", lambda *_args: True)

    assert not service.maybe_wake(
        conversation_id=str(conversation.id),
        parent_message_id=str(task.parent_message_id),
    )
    assert "notified" not in task.result_payload


def test_resume_task_consumes_pending_messages(monkeypatch):
    task = _task(
        status="lost",
        result_payload={"pending_messages": [{"text": "补充要求：只看官网"}]},
    )
    service = _service([task])
    captured = {}
    monkeypatch.setattr(
        service, "_dispatch_run", lambda **kwargs: captured.update(kwargs) or "run-2"
    )

    result = service.resume_task(
        task_session_id=str(task.id),
        account=SimpleNamespace(id=uuid4()),
    )

    assert result["ok"] is True
    assert result["run_id"] == "run-2"
    assert "继续子任务" in captured["text"]
    assert "补充要求：只看官网" in captured["text"]
    assert task.result_payload["pending_messages"] == []


def test_resume_task_rejects_running_task():
    task = _task(status="running")
    service = _service([task])

    result = service.resume_task(
        task_session_id=str(task.id), account=SimpleNamespace(id=uuid4())
    )

    assert result["ok"] is False


def test_queue_message_appends_and_caps():
    task = _task(status="running", result_payload={})
    service = _service([task])

    for index in range(12):
        assert service.queue_message(
            task_session_id=str(task.id), message=f"消息{index}"
        )["ok"]

    assert len(task.result_payload["pending_messages"]) == 10
    assert task.result_payload["pending_messages"][-1]["text"] == "消息11"


def test_take_pending_messages_clears_queue():
    task = _task(
        result_payload={"pending_messages": [{"text": "a"}, {"text": "b"}]}
    )
    service = _service([task])

    assert service.take_pending_messages(str(task.id)) == ["a", "b"]
    assert task.result_payload["pending_messages"] == []


def test_resume_task_without_account_uses_conversation_owner(monkeypatch):
    """自动恢复没有账号上下文时，从根会话的创建者取账号。"""
    task = _task(status="lost")
    conversation = SimpleNamespace(id=task.root_conversation_id, created_by=uuid4())
    service = _service([task], conversation=conversation)
    captured = {}
    monkeypatch.setattr(
        service, "_dispatch_run", lambda **kwargs: captured.update(kwargs) or "run-3"
    )

    result = service.resume_task(task_session_id=str(task.id))

    assert result["ok"] is True
    assert captured["account_id"] == str(conversation.created_by)
