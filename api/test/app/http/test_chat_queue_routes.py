"""对话排队路由：入队 / 列表 / 暂停 / 删除 / 认领 / 确认。"""

import sys
from types import SimpleNamespace

import pytest

from app.http import asgi_app, support
from app.http import schedule_assistant_routes as queue_routes
from internal.service.chat_queue_service import ChatQueueService

_ORIGINAL_RESOLVE_ACCOUNT = support._resolve_account


class _FakeRedis:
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
        return 1 if key in self.store else 0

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
        self.zsets.get(key, {}).pop(str(member), None)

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
def queue_client(monkeypatch):
    account = type("Account", (), {"id": "00000000-0000-0000-0000-000000000001"})()
    service = ChatQueueService(redis_client=_FakeRedis())

    async def _fake_resolve_account(account_id_override=None):
        return account, None

    async def _fake_resolve_queue_conversation(_account, _conversation_id):
        return SimpleNamespace(
            desktop_device_id=None,
            app_id=None,
            invoke_from="assistant_agent",
        )

    async def _fake_running(_conversation_id):
        return False

    def _fake_get_service(cls):
        if cls is ChatQueueService:
            return service
        raise AssertionError(f"unexpected service: {cls}")

    monkeypatch.setattr(support, "_resolve_account", _fake_resolve_account)
    for module in list(sys.modules.values()):
        if getattr(module, "_resolve_account", None) is _ORIGINAL_RESOLVE_ACCOUNT:
            monkeypatch.setattr(module, "_resolve_account", _fake_resolve_account)
    monkeypatch.setattr(
        queue_routes, "_resolve_queue_conversation", _fake_resolve_queue_conversation
    )
    monkeypatch.setattr(queue_routes, "_conversation_is_running", _fake_running)
    monkeypatch.setattr(
        queue_routes, "_active_run_for_conversation", lambda _cid: None
    )
    monkeypatch.setattr(queue_routes, "_get_service", _fake_get_service)
    return service, account


_CONVERSATION_ID = "11111111-1111-1111-1111-111111111111"


@pytest.mark.asyncio
async def test_queue_roundtrip(queue_client):
    _service, _account = queue_client
    async with asgi_app.quart_app.test_client() as client:
        created = await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue",
            json={"query": "先做 A", "image_urls": []},
        )
        body = await created.get_json()
        assert body["code"] == "success"
        item_id = body["data"]["item"]["id"]

        listed = await client.get(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue"
        )
        listed_body = await listed.get_json()
        assert listed_body["data"]["items"][0]["query"] == "先做 A"
        assert listed_body["data"]["paused"] is False
        assert listed_body["data"]["running"] is False

        paused = await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue/pause",
            json={"paused": True},
        )
        assert (await paused.get_json())["data"]["paused"] is True
        # 暂停时认领为空
        claimed = await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue/claim"
        )
        assert (await claimed.get_json())["data"]["item"] is None

        await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue/pause",
            json={"paused": False},
        )
        claimed = await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue/claim"
        )
        claimed_body = await claimed.get_json()
        assert claimed_body["data"]["item"]["id"] == item_id
        token = claimed_body["data"]["claim_token"]

        acked = await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue/ack",
            json={"item_id": item_id, "claim_token": token},
        )
        assert (await acked.get_json())["data"]["acknowledged"] is True


@pytest.mark.asyncio
async def test_enqueue_rejects_empty_query(queue_client):
    async with asgi_app.quart_app.test_client() as client:
        response = await client.post(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue",
            json={"query": "   "},
        )
        body = await response.get_json()
        assert body["code"] != "success"


@pytest.mark.asyncio
async def test_remove_item(queue_client):
    service, account = queue_client
    item = service.enqueue(_CONVERSATION_ID, account.id, query="删除我")
    async with asgi_app.quart_app.test_client() as client:
        response = await client.delete(
            f"/assistant-agent/conversations/{_CONVERSATION_ID}/queue/{item['id']}"
        )
        assert (await response.get_json())["data"]["removed"] is True
