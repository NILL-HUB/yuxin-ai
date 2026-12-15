import json
from datetime import UTC, datetime, timedelta

from internal.service.chat_run_service import ChatRunService


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.zsets = {}

    def _encode(self, value):
        return value if isinstance(value, bytes) else str(value).encode("utf-8")

    def setex(self, key, ttl, value):
        self.store[key] = self._encode(value)
        return True

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = self._encode(value)
        return True

    def rpush(self, key, value):
        self.store.setdefault(key, []).append(self._encode(value))
        return len(self.store[key])

    def lrange(self, key, start, end):
        values = self.store.get(key, [])
        start = max(int(start), 0)
        if end is None or int(end) < 0:
            return values[start:]
        return values[start:int(end) + 1]

    def llen(self, key):
        return len(self.store.get(key, []))

    def expire(self, key, ttl):
        return True

    def zadd(self, key, mapping):
        self.zsets.setdefault(key, {}).update(mapping)
        return len(mapping)

    def zrem(self, key, member):
        self.zsets.get(key, {}).pop(member, None)
        return 1

    def zrangebyscore(self, key, minimum, maximum):
        rows = self.zsets.get(key, {})
        return [
            member.encode("utf-8")
            for member, score in rows.items()
            if float(minimum) <= float(score) <= float(maximum)
        ]


def _service():
    return ChatRunService(redis_client=_FakeRedis())


def test_create_and_claim_are_single_owner():
    service = _service()
    run = service.create("account-1")

    assert run["status"] == "queued"
    assert service.get(run["run_id"])["account_id"] == "account-1"
    assert service.claim(run["run_id"]) is True
    assert service.claim(run["run_id"]) is False


def test_frames_replay_and_terminal_close():
    service = _service()
    run = service.create("account-1")
    service.mark_running(run["run_id"], conversation_id="c-1", message_id="m-1")
    service.append_frame(run["run_id"], "event: one\ndata:{}\n\n")
    service.append_frame(run["run_id"], "event: two\ndata:{}\n\n")
    service.finish(run["run_id"], "completed")

    frames = list(service.iter_frames(run["run_id"], after=0, max_idle_seconds=1))
    assert frames[0].startswith("event: ping")
    assert '"run_id"' in frames[0]
    assert frames[1] == "event: one\ndata:{}\n\n"
    assert frames[2] == "event: two\ndata:{}\n\n"

    replayed = list(service.iter_frames(run["run_id"], after=1, max_idle_seconds=1))
    assert replayed[0].startswith("event: ping")
    assert replayed[1] == "event: two\ndata:{}\n\n"


def test_cancel_flag_and_stale_cleanup():
    service = _service()
    run = service.create("account-1")
    service.request_cancel(run["run_id"])
    assert service.is_cancel_requested(run["run_id"]) is True

    status = service.get(run["run_id"])
    status["updated_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    service.redis_client.setex(
        service._status_key(run["run_id"]),
        3600,
        json.dumps(status),
    )
    service.redis_client.zadd("assistant:chat:runs:active", {run["run_id"]: 0})

    assert service.cleanup_stale_runs(max_age_seconds=60) == 1
    assert service.get(run["run_id"])["status"] == "failed"


def test_force_finish_closes_run_and_ignores_late_worker_finish():
    """强制收口后，worker 迟到的 finish 不得改回终态（用户点停止却等不到终态）。"""
    service = _service()
    run = service.create("account-1")
    service.mark_running(run["run_id"], conversation_id="c-1", message_id="m-1")

    forced = service.force_finish(run["run_id"], "cancelled", error="用户强制停止")
    assert forced["status"] == "cancelled"
    assert forced["force_closed"] is True
    assert forced["cancel_requested"] is True
    assert forced["error"] == "用户强制停止"

    # worker 仍在跑，迟到的 completed 不得覆盖强制收口
    late = service.finish(run["run_id"], "completed")
    assert late["status"] == "cancelled"
    assert late["error"] == "用户强制停止"
    assert late["force_closed"] is True


def test_task_is_registered_and_dispatched():
    """任务必须有 TASK_MODULES 登记、显式 import 与派发点（接线审查）。"""
    import inspect

    from app.http.celery_app import TASK_MODULES
    import app.http.schedule_assistant_routes as routes
    from internal.task.assistant_agent_tasks import run_assistant_agent_chat

    assert "internal.task.assistant_agent_tasks" in TASK_MODULES
    assert (
        run_assistant_agent_chat.name
        == "internal.task.assistant_agent_tasks.run_assistant_agent_chat"
    )
    source = inspect.getsource(routes)
    assert "ChatRunDispatchService.send_run_task" in source
    from internal.service import chat_run_dispatch_service as dispatcher_mod

    assert "internal.task.assistant_agent_tasks.run_assistant_agent_chat" in inspect.getsource(
        dispatcher_mod
    )


def test_missing_run_returns_error_frame():
    service = _service()
    frames = list(service.iter_frames("missing", after=0, max_idle_seconds=1))
    assert len(frames) == 1
    assert "event: error" in frames[0]
    assert json.loads(frames[0].split("data:", 1)[1])["observation"]


def test_task_parse_frame_extracts_event_and_payload():
    from internal.task.assistant_agent_tasks import _parse_frame

    event, data = _parse_frame(
        'event: agent_start\ndata:{"message_id":"m-1","conversation_id":"c-1"}\n\n'
    )
    assert event == "agent_start"
    assert data["message_id"] == "m-1"
    assert data["conversation_id"] == "c-1"

    assert _parse_frame("not-sse") == ("", {})


class _RunRecorder:
    def __init__(self, cancel: bool = False):
        self.frames = []
        self.finished = None
        self.forced = None
        self.progress = []
        self.cancel = cancel
        self.touched = 0

    def mark_running(self, run_id, **kwargs):
        return {"run_id": run_id, "status": "running", **kwargs}

    def get(self, run_id):
        if self.forced:
            return {"run_id": run_id, "status": self.forced["status"]}
        return {"run_id": run_id, "status": "running"}

    def request_cancel(self, run_id):
        self.cancel = True

    def force_finish(self, run_id, status="cancelled", **kwargs):
        self.forced = {"status": status, **kwargs}
        self.finished = {"status": status, **kwargs}

    def append_frame(self, run_id, frame):
        self.frames.append(frame)

    def touch(self, run_id):
        self.touched += 1

    def is_cancel_requested(self, run_id):
        return self.cancel

    def update_progress(self, run_id, **kwargs):
        self.progress.append(kwargs)

    def finish(self, run_id, status, **kwargs):
        self.finished = {"status": status, **kwargs}

    @staticmethod
    def error_frame(message):
        return f"event: error\ndata:{message}\n\n"


class _ChatService:
    def __init__(self, frames):
        self.frames = frames
        self.marked = []
        self.unmarked = []
        self.closed = False

    def chat(self, req, account, invoke_from="", resume=False, **kwargs):
        # `**kwargs` 必须留着：真实 service 的 chat() 还有 checkpoint_thread_id /
        # pre_authorized_tools 等关键字参数（2026-12-05 P0-2 加了
        # checkpoint_thread_id）。替身写死签名会让所有执行测试在
        # TypeError 上失败，而不是测到真实行为。
        self.extra_kwargs = dict(kwargs)
        def gen():
            try:
                for frame in self.frames:
                    yield frame
            finally:
                self.closed = True

        return gen()

    def mark_conversation_running(self, conversation_id):
        self.marked.append(conversation_id)

    def unmark_conversation_running(self, conversation_id):
        self.unmarked.append(conversation_id)


def test_execute_chat_run_persists_terminal_and_marks_conversation():
    from internal.task.assistant_agent_tasks import _execute_chat_run

    run = _RunRecorder()
    service = _ChatService(
        [
            'event: agent_start\ndata:{"message_id":"m-1","conversation_id":"c-1"}\n\n',
            'event: agent_message\ndata:{"answer":"hel"}\n\n',
            'event: agent_message\ndata:{"answer":"lo"}\n\n',
            'event: agent_end\ndata:{}\n\n',
        ]
    )

    result = _execute_chat_run(
        run_service=run,
        service=service,
        account=object(),
        req=object(),
        run_id="run-1",
    )

    assert result["status"] == "completed"
    assert run.finished == {
        "status": "completed",
        "error": "",
        "conversation_id": "c-1",
        "message_id": "m-1",
    }
    assert service.marked == ["c-1"]
    assert service.unmarked == ["c-1"]
    assert run.frames[0].startswith("event: agent_start")
    assert run.progress[-1]["answer_preview"] == "hello"


def test_execute_chat_run_honours_cancel_flag():
    from internal.task.assistant_agent_tasks import _execute_chat_run

    run = _RunRecorder(cancel=True)
    service = _ChatService(
        ['event: agent_start\ndata:{"message_id":"m-1","conversation_id":"c-1"}\n\n']
    )

    result = _execute_chat_run(
        run_service=run,
        service=service,
        account=object(),
        req=object(),
        run_id="run-1",
    )

    assert result["status"] == "cancelled"
    assert service.closed is True
    assert service.unmarked == ["c-1"]




def test_execute_chat_run_timeout_watchdog_force_finishes(monkeypatch):
    """worker 卡在慢工具里时，墙钟看门狗必须主动收口 running 状态。"""
    import time as _time

    from internal.core.agent.entities import agent_entity
    from internal.task.assistant_agent_tasks import _execute_chat_run

    monkeypatch.setattr(
        agent_entity, "resolve_agent_hard_runtime_seconds", lambda: 0.2
    )

    class _BlockingChatService(_ChatService):
        def chat(self, req, account, invoke_from="", resume=False, **kwargs):
            def gen():
                yield 'event: agent_start\ndata:{"message_id":"m-1","conversation_id":"c-1"}\n\n'
                deadline = _time.monotonic() + 1.5
                while _time.monotonic() < deadline:
                    yield 'event: agent_message\ndata:{"answer":"."}\n\n'
                    _time.sleep(0.05)

            return gen()

    run = _RunRecorder()
    result = _execute_chat_run(
        run_service=run,
        service=_BlockingChatService([]),
        account=object(),
        req=object(),
        run_id="run-1",
    )

    assert run.forced is not None
    assert run.forced["status"] == "failed"
    assert "硬上限" in run.forced["error"]
    assert run.cancel is True
    assert result["status"] == "failed"
    assert result["conversation_id"] == "c-1"


def test_finish_records_failure_classification():
    """失败类别/可重试要进 run 状态，供前端展示「继续执行」与排查。"""
    service = _service()
    run = service.create("account-1")
    service.mark_running(run["run_id"])

    saved = service.finish(
        run["run_id"],
        "failed",
        error="网络波动",
        failure_kind="transient",
        retryable=True,
    )

    assert saved["status"] == "failed"
    assert saved["failure_kind"] == "transient"
    assert saved["retryable"] is True


def test_execute_chat_run_parses_structured_error_frame():
    from internal.task.assistant_agent_tasks import _execute_chat_run

    run = _RunRecorder()
    service = _ChatService(
        [
            'event: agent_start\ndata:{"message_id":"m-1","conversation_id":"c-1"}\n\n',
            'event: error\ndata:{"observation":"网络波动，已自动重试","error_code":"network_error","failure_kind":"transient","retryable":true}\n\n',
        ]
    )

    result = _execute_chat_run(
        run_service=run,
        service=service,
        account=object(),
        req=object(),
        run_id="run-1",
    )

    assert result["status"] == "failed"
    assert run.finished["status"] == "failed"
    assert run.finished["failure_kind"] == "transient"
    assert run.finished["retryable"] is True


def test_finish_records_resume_token():
    service = _service()
    run = service.create("account-1")
    saved = service.finish(
        run["run_id"],
        "failed",
        resume_token={"thread_id": "conv:c1:default_agent", "agent": "default_agent"},
    )
    assert saved["resume_token"]["thread_id"] == "conv:c1:default_agent"


def test_execute_chat_run_parses_resume_token_and_passes_resume_flag():
    from internal.task.assistant_agent_tasks import _execute_chat_run

    run = _RunRecorder()
    service = _ChatService(
        [
            'event: agent_start\ndata:{"message_id":"m-1","conversation_id":"c-1"}\n\n',
            'event: error\ndata:{"observation":"执行失败","error_code":"agent_execution_failed","resume_token":{"thread_id":"conv:c-1:default_agent","agent":"default_agent"}}\n\n',
        ]
    )
    service.resume_seen = None

    original_chat = service.chat
    def _chat(req, account, invoke_from="", resume=False, **kwargs):
        # `**kwargs` 透传：真实 chat() 还有 checkpoint_thread_id 等参数
        # （2026-12-05 P0-2 新增）。替身写死签名会 TypeError。
        service.resume_seen = resume
        return original_chat(
            req, account, invoke_from=invoke_from, resume=resume, **kwargs
        )
    service.chat = _chat

    _execute_chat_run(
        run_service=run,
        service=service,
        account=object(),
        req=object(),
        run_id="run-1",
        resume=True,
    )

    assert service.resume_seen is True
    assert run.finished["resume_token"]["agent"] == "default_agent"


def test_started_frame_omits_empty_ids():
    """引导帧只带非空标识。

    背景（2026-11-21 实测）：run 刚创建时 conversation_id 尚未解析，早期实现
    仍输出 ``"conversation_id": ""``；按「首个带 id 的帧为准」的客户端会把会话
    id 锁成空串，之后 agent_start 的真值被忽略 → 每轮都新建会话、多轮上下文
    全丢（QA 实测 9 轮落在 9 个独立会话里）。
    """
    frame = ChatRunService.started_frame(
        {"run_id": "run-1", "status": "queued", "conversation_id": "", "message_id": ""}
    )
    payload = json.loads(frame.split("data:", 1)[1].strip())
    assert payload["run_id"] == "run-1"
    assert payload["synthetic"] is True
    assert "conversation_id" not in payload
    assert "message_id" not in payload


def test_started_frame_carries_ids_when_known():
    frame = ChatRunService.started_frame(
        {
            "run_id": "run-2",
            "status": "running",
            "conversation_id": "c-1",
            "message_id": "m-1",
        }
    )
    payload = json.loads(frame.split("data:", 1)[1].strip())
    assert payload["conversation_id"] == "c-1"
    assert payload["message_id"] == "m-1"
