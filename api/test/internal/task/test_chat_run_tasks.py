"""外部入口 run 执行器：流消费、终态与停止语义。"""

import json
from types import SimpleNamespace

import pytest

from internal.task import chat_run_tasks


class _FakeRunService:
    def __init__(self):
        self.frames = []
        self.marked = None
        self.cancelled = False
        self.finish_args = None

    def append_frame(self, run_id, frame):
        self.frames.append(frame)

    def mark_running(self, run_id, *, conversation_id="", message_id=""):
        self.marked = {"conversation_id": conversation_id, "message_id": message_id}

    def is_cancel_requested(self, run_id):
        return self.cancelled

    def update_progress(self, run_id, **kwargs):
        self.progress = kwargs

    def finish(self, run_id, status, **kwargs):
        self.finish_args = (status, kwargs)

    @staticmethod
    def error_frame(text):
        return f"event: error\ndata:{json.dumps({'error': text})}\n\n"


def _frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata:{json.dumps(data)}\n\n"


@pytest.fixture(autouse=True)
def _mock_running_markers(monkeypatch):
    import internal.service.conversation_running as running

    monkeypatch.setattr(running, "mark_conversation_running", lambda *a, **k: None)
    monkeypatch.setattr(running, "unmark_conversation_running", lambda *a, **k: None)


def test_consume_stream_completes_and_marks_conversation():
    service = _FakeRunService()
    stream = iter(
        [
            _frame("agent_start", {"conversation_id": "c1", "message_id": "m1"}),
            _frame("agent_message", {"answer": "hi"}),
        ]
    )

    result = chat_run_tasks._consume_stream(service, "run-1", stream, "app_debug")

    assert service.marked == {"conversation_id": "c1", "message_id": "m1"}
    assert result["status"] == "completed"
    assert service.finish_args[0] == "completed"
    assert service.finish_args[1]["conversation_id"] == "c1"
    assert len(service.frames) == 2


def test_consume_stream_captures_ids_from_any_frame():
    service = _FakeRunService()
    stream = iter(
        [
            _frame("orchestrator_routing", {"intent": "x"}),
            _frame(
                "agent_message",
                {"answer": "OK", "conversation_id": "c2", "message_id": "m2"},
            ),
        ]
    )

    result = chat_run_tasks._consume_stream(service, "run-1", stream, "app_debug")

    assert service.marked == {"conversation_id": "c2", "message_id": "m2"}
    assert result["conversation_id"] == "c2"
    assert result["message_id"] == "m2"
    assert service.finish_args[1]["message_id"] == "m2"


def test_consume_stream_reports_error_frame():
    service = _FakeRunService()
    stream = iter(
        [
            _frame("agent_start", {"conversation_id": "c1", "message_id": "m1"}),
            _frame("error", {"observation": "boom"}),
        ]
    )

    result = chat_run_tasks._consume_stream(service, "run-1", stream, "web_app")

    assert result["status"] == "failed"
    assert service.finish_args[1]["error"] == "boom"


class _ClosableStream:
    """可关闭的帧迭代器（生成器对象的 close 只读，测试用自定义类）。"""

    def __init__(self, frames, on_second=None):
        self._frames = list(frames)
        self._index = 0
        self._on_second = on_second
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._index >= len(self._frames):
            raise StopIteration
        if self._index == 1 and self._on_second:
            self._on_second()
        frame = self._frames[self._index]
        self._index += 1
        return frame

    def close(self):
        self.closed = True


def test_consume_stream_cancelled_closes_generator(monkeypatch):
    service = _FakeRunService()
    # 每帧都检查取消（不修改全局 time.monotonic，避免影响 DB 连接池计时）
    monkeypatch.setattr(chat_run_tasks, "_CANCEL_CHECK_INTERVAL_SECONDS", 0.0)
    stream = _ClosableStream(
        [
            _frame("agent_start", {"conversation_id": "c1", "message_id": "m1"}),
            _frame("agent_message", {"answer": "partial"}),
            _frame("agent_message", {"answer": "more"}),
        ],
        on_second=lambda: setattr(service, "cancelled", True),
    )

    result = chat_run_tasks._consume_stream(service, "run-1", stream, "admin_debug")

    assert result["status"] == "cancelled"
    assert stream.closed is True


def test_build_stream_rejects_unknown_entry_kind():
    with pytest.raises(ValueError):
        chat_run_tasks._build_stream({"entry_kind": "unknown"}, SimpleNamespace())


def test_consume_stream_finalizes_message_on_failure(monkeypatch):
    """外部入口失败必须写 message 终态，否则会话永久停在“思考中”。"""
    calls = []
    monkeypatch.setattr(
        "internal.service.message_finalize_service.finalize_interrupted_message",
        lambda **kwargs: calls.append(kwargs),
    )
    service = _FakeRunService()
    stream = iter(
        [
            _frame("agent_start", {"conversation_id": "c1", "message_id": "m1"}),
            _frame("error", {"observation": "模型不可用"}),
        ]
    )

    result = chat_run_tasks._consume_stream(service, "run-1", stream, "app_debug")

    assert result["status"] == "failed"
    assert calls == [{"message_id": "m1", "status_code": "failed", "error": "模型不可用"}]


def test_consume_stream_admin_agent_captures_conversation_without_message_id():
    """管理端 Agent 帧只带 conversation_id（无 message_id），run 仍须记住会话。"""
    service = _FakeRunService()
    stream = iter(
        [
            _frame("message", {"conversation_id": "c-admin"}),
            _frame("answer", {"answer": "已查看现状"}),
            _frame("end", {}),
        ]
    )

    result = chat_run_tasks._consume_stream(service, "run-admin", stream, "admin_agent")

    assert service.marked == {"conversation_id": "c-admin", "message_id": ""}
    assert service.progress["conversation_id"] == "c-admin"
    assert service.progress["answer_preview"] == "已查看现状"
    assert result["status"] == "completed"
    assert service.finish_args[1]["conversation_id"] == "c-admin"


def test_build_stream_admin_agent_uses_live_permissions(monkeypatch):
    from uuid import uuid4

    admin_id = uuid4()
    agent_id = uuid4()
    conversation_id = uuid4()
    recorded = {}

    class _AdminChatStub:
        def chat(self, **kwargs):
            recorded.update(kwargs)
            yield "event: end\ndata:{}\n\n"

    captured_permissions = {}

    def _fake_resolve(uid):
        captured_permissions["uid"] = uid
        return ["agent_pool:manage"]

    monkeypatch.setattr(chat_run_tasks, "_resolve_admin_permissions", _fake_resolve)
    stub = _AdminChatStub()
    monkeypatch.setattr(
        chat_run_tasks, "_get_admin_agent_chat_service", lambda: stub
    )

    cancel_check = lambda: False
    stream = chat_run_tasks._build_stream(
        {
            "entry_kind": "admin_agent",
            "query": "看看现状",
            "conversation_id": str(conversation_id),
            "entry_payload": {
                "agent_id": str(agent_id),
                "admin_user_id": str(admin_id),
            },
        },
        None,
        cancel_check=cancel_check,
    )

    assert list(stream) == ["event: end\ndata:{}\n\n"]
    assert captured_permissions["uid"] == admin_id
    assert recorded["agent_id"] == agent_id
    assert recorded["admin_user_id"] == admin_id
    assert recorded["admin_permissions"] == ["agent_pool:manage"]
    assert recorded["query"] == "看看现状"
    assert recorded["conversation_id"] == conversation_id
    assert recorded["cancel_check"] is cancel_check


def test_resolve_admin_permissions_rejects_inactive_admin(monkeypatch):
    from uuid import uuid4

    import internal.extension.database_extension as db_ext

    class _InactiveAdmin:
        is_active = False

    class _Query:
        def filter(self, *args, **kwargs):
            return self

        def one_or_none(self):
            return _InactiveAdmin()

    fake_db = SimpleNamespace(session=SimpleNamespace(query=lambda *a, **k: _Query()))
    monkeypatch.setattr(db_ext, "db", fake_db, raising=False)

    with pytest.raises(PermissionError):
        chat_run_tasks._resolve_admin_permissions(uuid4())


def test_resolve_admin_permissions_recomputes_role_codes(monkeypatch):
    from uuid import uuid4

    import internal.extension.database_extension as db_ext
    import internal.service.admin_user_service as admin_user_mod

    admin_id = uuid4()
    captured = {}

    class _ActiveAdmin:
        is_active = True

    class _Query:
        def filter(self, *args, **kwargs):
            return self

        def one_or_none(self):
            return _ActiveAdmin()

    fake_session = SimpleNamespace(query=lambda *a, **k: _Query())
    fake_db = SimpleNamespace(session=fake_session)
    monkeypatch.setattr(db_ext, "db", fake_db, raising=False)

    class _FakeAdminUserService:
        def __init__(self, session=None):
            captured["session"] = session

        def get_permission_codes_for(self, admin_user_id):
            captured["admin_user_id"] = admin_user_id
            return ["agent_pool:manage"]

    monkeypatch.setattr(admin_user_mod, "AdminUserService", _FakeAdminUserService)

    assert chat_run_tasks._resolve_admin_permissions(admin_id) == ["agent_pool:manage"]
    assert captured["admin_user_id"] == admin_id
    assert captured["session"] is fake_session
