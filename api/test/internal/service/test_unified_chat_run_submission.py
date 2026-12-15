"""Phase 4：对话入口提交元数据统一（邮件 / 后台唤醒 / 工作项恢复）。

所有非 HTTP 入口都改走 ChatRunDispatchService（同一 payload 构造 + 同一 send_task
投递 + 同一 dispatch_source 台账），不再各自拼 run_service.create + .delay()。
"""
import json
from types import SimpleNamespace
from uuid import uuid4

from internal.service.background_task_wake_service import BackgroundTaskWakeService
from internal.service.chat_run_dispatch_service import ChatRunDispatchService
from internal.service.proactive_email_service import ProactiveEmailService
from internal.service.work_item_service import WorkItemService


class _FakeDispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, **kwargs):
        self.calls.append(kwargs)
        return "run-xxx"


def test_email_reply_uses_unified_run_dispatch():
    service = ProactiveEmailService(session=SimpleNamespace())
    dispatcher = _FakeDispatcher()
    service._chat_run_dispatcher = lambda: dispatcher
    account = SimpleNamespace(id=uuid4())
    outbox = SimpleNamespace(
        id=uuid4(),
        conversation_id=None,
        last_inbound_message_id="<last@example.com>",
        token="thread-token",
        subject="【钰见我·小钰动态】动态标题",
    )

    run_id = service._trigger_agent(account=account, text="请继续帮我处理", outbox=outbox)

    assert run_id == "run-xxx"
    assert len(dispatcher.calls) == 1
    call = dispatcher.calls[0]
    assert call["account_id"] == str(account.id)
    assert call["entry_kind"] == "assistant_agent"
    assert call["dispatch_source"] == "proactive_email"
    assert call["query"] == "请继续帮我处理"
    extra = call["extra_task_payload"]
    assert extra["new_conversation"] is True
    assert extra["email_outbox_id"] == str(outbox.id)
    assert extra["email_reply_to"] == "<last@example.com>"
    assert extra["email_token"] == "thread-token"
    assert extra["email_subject"] == "【钰见我·小钰动态】动态标题"


def test_background_wake_uses_unified_run_dispatch(monkeypatch):
    captured = {}

    def _fake_dispatch(self, **kwargs):
        captured.update(kwargs)
        return "run-wake"

    monkeypatch.setattr(ChatRunDispatchService, "dispatch", _fake_dispatch)
    service = BackgroundTaskWakeService(
        db=SimpleNamespace(), redis_client=SimpleNamespace()
    )

    run_id = service._dispatch_run(
        account_id="acc-1", conversation_id="conv-1", text="[后台任务完成]"
    )

    assert run_id == "run-wake"
    assert captured["account_id"] == "acc-1"
    assert captured["conversation_id"] == "conv-1"
    assert captured["query"] == "[后台任务完成]"
    assert captured["entry_kind"] == "assistant_agent"
    assert captured["dispatch_source"] == "background_wake"
    assert captured["extra_task_payload"] == {"new_conversation": False}


def test_work_item_resume_uses_unified_run_dispatch(monkeypatch):
    captured = {}

    def _fake_dispatch(self, **kwargs):
        captured.update(kwargs)
        return "run-resume"

    monkeypatch.setattr(ChatRunDispatchService, "dispatch", _fake_dispatch)
    service = WorkItemService.__new__(WorkItemService)
    service.db = SimpleNamespace()
    service.redis_client = SimpleNamespace()
    transitions = []
    service.transition = lambda *args, **kwargs: transitions.append((args, kwargs))
    row = SimpleNamespace(
        id=uuid4(),
        owner_account_id=uuid4(),
        assignment={},
        resume={},
    )
    spec = {
        "payload": {
            "query": "继续任务",
            "conversation_id": "conv-9",
            "image_urls": ["img"],
            "audio_urls": ["aud"],
            "video_urls": ["vid"],
            "file_urls": ["file"],
            "device_id": "dev-1",
            "reasoning_effort": "high",
            "new_conversation": True,
        }
    }

    result = service._resume_chat_run(row, spec)

    assert result == {
        "kind": "chat_run",
        "run_id": "run-resume",
        "work_item_id": str(row.id),
    }
    assert captured["account_id"] == str(row.owner_account_id)
    assert captured["conversation_id"] == "conv-9"
    assert captured["query"] == "继续任务"
    assert captured["entry_kind"] == "assistant_agent"
    assert captured["dispatch_source"] == "work_item_resume"
    assert captured["image_urls"] == ["img"]
    assert captured["audio_urls"] == ["aud"]
    assert captured["video_urls"] == ["vid"]
    assert captured["file_urls"] == ["file"]
    assert captured["device_id"] == "dev-1"
    assert captured["reasoning_effort"] == "high"
    assert captured["extra_task_payload"] == {
        "resume": True,
        "work_item_id": str(row.id),
        "new_conversation": True,
    }
    assert transitions and transitions[0][1]["payload"] == {"run_id": "run-resume"}
