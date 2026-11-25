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
