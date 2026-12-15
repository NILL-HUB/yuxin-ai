import importlib
import json
import time
from uuid import uuid4

import pytest

from internal.service.chat_queue_service import ChatQueueService
from internal.service.chat_run_dispatch_service import (
    CONVERSATION_RUNNING_KEY_PREFIX,
    ChatRunDispatchService,
)
from internal.service.chat_run_service import ChatRunService


class _FakeRedis:
    """最小 Redis 替身：覆盖 run/队列/派发锁用到的操作。"""

    def __init__(self):
        self.store = {}
        self.zsets = {}

    @staticmethod
    def _encode(value):
        return value if isinstance(value, bytes) else str(value).encode("utf-8")

    def setex(self, key, ttl, value):
        self.store[key] = self._encode(value)
        return True

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = self._encode(value)
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
            self.zsets.pop(key, None)

    def exists(self, key):
        return 1 if key in self.store or key in self.zsets else 0

    def incr(self, key):
        current = int(self.store.get(key) or 0) + 1
        self.store[key] = self._encode(current)
        return current

    def expire(self, key, ttl):
        return True

    def rpush(self, key, value):
        self.store.setdefault(key, []).append(self._encode(value))

    def lpush(self, key, value):
        self.store.setdefault(key, []).insert(0, self._encode(value))

    def lpop(self, key):
        values = self.store.get(key)
        return values.pop(0) if values else None

    def lrange(self, key, start, end):
        values = list(self.store.get(key, []))
        return values[start:] if int(end) < 0 else values[start : int(end) + 1]

    def llen(self, key):
        return len(self.store.get(key, []))

    def lrem(self, key, count, value):
        values = self.store.get(key, [])
        encoded = self._encode(value)
        self.store[key] = [row for row in values if row != encoded]
        return len(values) - len(self.store[key])

    def zadd(self, key, mapping):
        self.zsets.setdefault(key, {}).update(mapping)

    def zrem(self, key, member):
        rows = self.zsets.get(key, {})
        rows.pop(str(member), None)

    def zrange(self, key, start, end, withscores=False):
        rows = sorted(self.zsets.get(key, {}).items(), key=lambda item: item[1])
        sliced = rows[start:] if int(end) < 0 else rows[start : int(end) + 1]
        if withscores:
            return sliced
        return [member.encode("utf-8") for member, _ in sliced]

    def zrangebyscore(self, key, minimum, maximum):
        return [
            member.encode("utf-8")
            for member, score in self.zsets.get(key, {}).items()
            if float(minimum) <= float(score) <= float(maximum)
        ]


@pytest.fixture()
def redis_client():
    return _FakeRedis()


def _mock_send_task(monkeypatch):
    calls = []

    class _Sent:
        id = "task-1"

    def _fake_send_task(task_name, **kwargs):
        calls.append({"task": task_name, **kwargs})
        return _Sent()

    from app.http import celery_app as celery_mod

    monkeypatch.setattr(celery_mod.celery_app, "send_task", _fake_send_task)
    return calls


def _enqueue(redis_client, conversation_id="conv-1", entry_kind="assistant_agent"):
    service = ChatQueueService(redis_client=redis_client)
    return service.enqueue(
        conversation_id,
        uuid4(),
        query="排队任务",
        device_id="device-1",
        entry_kind=entry_kind,
        entry_payload={"app_id": "app-1"},
    )


def test_dispatch_next_from_queue_creates_run_and_pops(monkeypatch, redis_client):
    calls = _mock_send_task(monkeypatch)
    item = _enqueue(redis_client)
    service = ChatRunDispatchService(db=None, redis_client=redis_client)

    result = service.dispatch_next_from_queue("conv-1")

    assert result is not None
    assert result["item"]["id"] == item["id"]
    assert len(calls) == 1
    assert calls[0]["task"] == "internal.task.assistant_agent_tasks.run_assistant_agent_chat"
    assert calls[0]["queue"] == "celery"
    payload = calls[0]["args"][2]
    assert payload["conversation_id"] == "conv-1"
    assert payload["device_id"] == "device-1"
    run = ChatRunService(redis_client=redis_client).get(result["run_id"])
    assert run["entry_kind"] == "assistant_agent"
    assert run["queue_item_id"] == item["id"]
    assert ChatQueueService(redis_client=redis_client).list_items("conv-1") == []


def test_build_task_payload_defaults_and_extra_override():
    payload = ChatRunDispatchService.build_task_payload(
        query="hi",
        conversation_id="conv-1",
        image_urls=["i"],
        audio_urls=["a"],
        video_urls=["v"],
        file_urls=["f"],
        device_id="dev",
        reasoning_effort="high",
        extra={
            "resume": True,
            "checkpoint_thread_id": "thr-1",
            "new_conversation": True,
            "email_token": "tok",
        },
    )

    assert payload["query"] == "hi"
    assert payload["conversation_id"] == "conv-1"
    assert payload["image_urls"] == ["i"]
    assert payload["audio_urls"] == ["a"]
    assert payload["video_urls"] == ["v"]
    assert payload["file_urls"] == ["f"]
    assert payload["device_id"] == "dev"
    assert payload["reasoning_effort"] == "high"
    assert payload["resume"] is True
    assert payload["checkpoint_thread_id"] == "thr-1"
    assert payload["new_conversation"] is True
    assert payload["email_token"] == "tok"


def test_dispatch_applies_extra_task_payload(monkeypatch, redis_client):
    calls = _mock_send_task(monkeypatch)
    service = ChatRunDispatchService(db=None, redis_client=redis_client)

    run_id = service.dispatch(
        account_id="acc-1",
        conversation_id="conv-1",
        query="hi",
        entry_kind="assistant_agent",
        file_urls=["f1"],
        extra_task_payload={
            "resume": True,
            "checkpoint_thread_id": "thr-9",
            "email_token": "tok-9",
        },
    )

    payload = calls[0]["args"][2]
    assert payload["resume"] is True
    assert payload["checkpoint_thread_id"] == "thr-9"
    assert payload["email_token"] == "tok-9"
    assert payload["file_urls"] == ["f1"]
    assert ChatRunService(redis_client=redis_client).get(run_id)["query"] == "hi"


@pytest.mark.parametrize("entry_kind", ["app_debug", "web_app", "admin_debug", "admin_agent"])
def test_dispatch_next_dispatches_external_entry_kinds(monkeypatch, redis_client, entry_kind):
    calls = _mock_send_task(monkeypatch)
    item = _enqueue(redis_client, entry_kind=entry_kind)
    service = ChatRunDispatchService(db=None, redis_client=redis_client)

    result = service.dispatch_next_from_queue("conv-1")

    assert result is not None
    assert result["item"]["id"] == item["id"]
    assert len(calls) == 1
    assert calls[0]["task"] == "internal.task.chat_run_tasks.run_external_chat"
    assert calls[0]["queue"] == "celery"
    payload = calls[0]["args"][2]
    assert payload["entry_kind"] == entry_kind
    assert payload["entry_payload"] == {"app_id": "app-1"}
    run = ChatRunService(redis_client=redis_client).get(result["run_id"])
    assert run["entry_kind"] == entry_kind
    assert run["queue_item_id"] == item["id"]
    assert ChatQueueService(redis_client=redis_client).list_items("conv-1") == []


def test_dispatch_next_skips_when_paused(monkeypatch, redis_client):
    calls = _mock_send_task(monkeypatch)
    _enqueue(redis_client)
    queue_service = ChatQueueService(redis_client=redis_client)
    queue_service.set_paused("conv-1", True)

    result = ChatRunDispatchService(db=None, redis_client=redis_client).dispatch_next_from_queue(
        "conv-1"
    )

    assert result is None
    assert calls == []
    assert len(queue_service.list_items("conv-1")) == 1


def test_dispatch_next_skips_when_conversation_running(monkeypatch, redis_client):
    calls = _mock_send_task(monkeypatch)
    _enqueue(redis_client)
    redis_client.setex(f"{CONVERSATION_RUNNING_KEY_PREFIX}conv-1", 600, "1")

    result = ChatRunDispatchService(db=None, redis_client=redis_client).dispatch_next_from_queue(
        "conv-1"
    )

    assert result is None
    assert calls == []


def test_dispatch_failure_restores_item_and_pauses_after_three(monkeypatch, redis_client):
    def _boom(task_name, **kwargs):
        raise RuntimeError("broker down")

    from app.http import celery_app as celery_mod

    monkeypatch.setattr(celery_mod.celery_app, "send_task", _boom)
    _enqueue(redis_client)
    service = ChatRunDispatchService(db=None, redis_client=redis_client)
    queue_service = ChatQueueService(redis_client=redis_client)

    for _ in range(3):
        assert service.dispatch_next_from_queue("conv-1") is None

    # 每次失败都回退到队首；连续 3 次后暂停队列，避免无限重试
    assert len(queue_service.list_items("conv-1")) == 1
    assert queue_service.is_paused("conv-1") is True


def test_dispatch_fails_run_when_send_task_returns_no_id(monkeypatch, redis_client):
    class _NoId:
        id = ""

    from app.http import celery_app as celery_mod

    monkeypatch.setattr(celery_mod.celery_app, "send_task", lambda *a, **k: _NoId())
    item = _enqueue(redis_client)
    service = ChatRunDispatchService(db=None, redis_client=redis_client)

    assert service.dispatch_next_from_queue("conv-1") is None
    assert len(ChatQueueService(redis_client=redis_client).list_items("conv-1")) == 1


def test_dispatch_skips_unknown_entry_kind(monkeypatch, redis_client):
    calls = _mock_send_task(monkeypatch)
    _enqueue(redis_client, entry_kind="unknown_kind")

    result = ChatRunDispatchService(db=None, redis_client=redis_client).dispatch_next_from_queue(
        "conv-1"
    )

    assert result is None
    assert calls == []
    # 非 run 化入口的项放回队列，等扩展或在线客户端认领
    assert len(ChatQueueService(redis_client=redis_client).list_items("conv-1")) == 1


def test_chat_run_frame_count_and_active_lookup(redis_client):
    service = ChatRunService(redis_client=redis_client)
    run = service.create(uuid4(), entry_kind="app_debug")
    run_id = run["run_id"]
    service.set_request(run_id, query="q", conversation_id="conv-9")
    service.append_frame(run_id, "event: ping\ndata:{}\n\n")
    service.append_frame(run_id, "event: agent_message\ndata:{}\n\n")

    status = service.get(run_id)
    assert status["entry_kind"] == "app_debug"
    assert status["frame_count"] == 2

    active = service.get_active_for_conversation("conv-9")
    assert active is not None
    assert active["run_id"] == run_id

    service.finish(run_id, "completed")
    assert service.get_active_for_conversation("conv-9") is None
