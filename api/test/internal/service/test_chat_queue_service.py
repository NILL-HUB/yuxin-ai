import json
import time
from uuid import uuid4

import pytest

from internal.service.chat_queue_service import (
    ACTIVE_KEY_PREFIX,
    MAX_ITEMS,
    PAUSED_KEY_PREFIX,
    QUEUE_KEY_PREFIX,
    ChatQueueFullError,
    ChatQueueService,
)


class _FakeRedis:
    """最小 Redis 替身：覆盖 ChatQueueService 用到的 list/zset/string 操作。"""

    def __init__(self):
        self.store = {}
        self.zsets = {}
        self.ttl = {}

    @staticmethod
    def _encode(value):
        return value if isinstance(value, bytes) else str(value).encode("utf-8")

    def setex(self, key, ttl, value):
        self.store[key] = self._encode(value)
        self.ttl[key] = ttl
        return True

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = self._encode(value)
        if ex:
            self.ttl[key] = ex
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, *keys):
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
            if key in self.zsets:
                del self.zsets[key]
                removed += 1
        return removed

    def exists(self, key):
        return 1 if key in self.store else 0

    def expire(self, key, ttl):
        self.ttl[key] = ttl
        return True

    def rpush(self, key, value):
        self.store.setdefault(key, []).append(self._encode(value))
        return len(self.store[key])

    def lpush(self, key, value):
        self.store.setdefault(key, []).insert(0, self._encode(value))
        return len(self.store[key])

    def lpop(self, key):
        values = self.store.get(key)
        if not values:
            return None
        return values.pop(0)

    def lrange(self, key, start, end):
        values = list(self.store.get(key, []))
        start = max(int(start), 0)
        if end is None or int(end) < 0:
            return values[start:]
        return values[start : int(end) + 1]

    def llen(self, key):
        return len(self.store.get(key, []))

    def lrem(self, key, count, value):
        values = self.store.get(key, [])
        encoded = self._encode(value)
        removed = 0
        kept = []
        for row in values:
            if row == encoded and (count == 0 or removed < int(count)):
                removed += 1
                continue
            kept.append(row)
        self.store[key] = kept
        return removed

    def zadd(self, key, mapping):
        rows = self.zsets.setdefault(key, {})
        rows.update(mapping)
        return len(mapping)

    def zrem(self, key, member):
        rows = self.zsets.get(key, {})
        key_member = member if isinstance(member, str) else self._encode(member).decode()
        removed = 1 if rows.pop(str(key_member), None) is not None else 0
        return removed

    def zrange(self, key, start, end, withscores=False):
        rows = self.zsets.get(key, {})
        items = sorted(rows.items(), key=lambda item: item[1])
        start = max(int(start), 0)
        sliced = items[start:] if int(end) < 0 else items[start : int(end) + 1]
        if withscores:
            return sliced
        return [member.encode("utf-8") for member, _ in sliced]

    def zrangebyscore(self, key, minimum, maximum):
        rows = self.zsets.get(key, {})
        return [
            member.encode("utf-8")
            for member, score in rows.items()
            if float(minimum) <= float(score) <= float(maximum)
        ]


@pytest.fixture()
def service():
    return ChatQueueService(redis_client=_FakeRedis())


def _enqueue(service, conversation_id="conv-1", query="任务"):
    return service.enqueue(
        conversation_id,
        uuid4(),
        query=query,
        image_urls=["https://example.com/a.png"],
        device_id="device-1",
        reasoning_effort="high",
    )


def test_enqueue_and_list_are_fifo(service):
    first = _enqueue(service, query="第一条")
    second = _enqueue(service, query="第二条")

    items = service.list_items("conv-1")

    assert [item["id"] for item in items] == [first["id"], second["id"]]
    assert items[0]["query"] == "第一条"
    assert items[0]["image_urls"] == ["https://example.com/a.png"]
    assert items[0]["device_id"] == "device-1"
    assert items[0]["reasoning_effort"] == "high"


def test_enqueue_rejects_empty_query(service):
    with pytest.raises(ValueError):
        service.enqueue("conv-1", uuid4(), query="   ")


def test_enqueue_rejects_when_full(service):
    for index in range(MAX_ITEMS):
        _enqueue(service, query=f"任务{index}")

    with pytest.raises(ChatQueueFullError):
        _enqueue(service, query="超限")


def test_remove_only_target_item(service):
    first = _enqueue(service, query="保留")
    second = _enqueue(service, query="删除")

    assert service.remove("conv-1", second["id"]) is True
    assert [item["id"] for item in service.list_items("conv-1")] == [first["id"]]


def test_pause_blocks_claim_and_resume_allows(service):
    _enqueue(service)
    service.set_paused("conv-1", True)

    assert service.is_paused("conv-1") is True
    assert service.claim_next("conv-1") is None

    service.set_paused("conv-1", False)
    assert service.claim_next("conv-1") is not None


def test_claim_is_serial_across_clients(service):
    first = _enqueue(service, query="一")
    second = _enqueue(service, query="二")

    claimed = service.claim_next("conv-1")
    assert claimed is not None
    assert claimed["item"]["id"] == first["id"]

    # 第一个客户端还没 ack：第二个客户端不能抢到，避免多端重复发送。
    assert service.claim_next("conv-1") is None

    service.ack("conv-1", first["id"], claimed["claim_token"])
    next_claimed = service.claim_next("conv-1")
    assert next_claimed is not None
    assert next_claimed["item"]["id"] == second["id"]


def test_claim_empty_queue_returns_none_and_releases_lock(service):
    assert service.claim_next("conv-1") is None
    # 锁没有被残留占用：入队后仍可正常认领。
    _enqueue(service)
    assert service.claim_next("conv-1") is not None


def test_ack_releases_active_lock(service):
    _enqueue(service)
    claimed = service.claim_next("conv-1")
    service.ack("conv-1", claimed["item"]["id"], claimed["claim_token"])

    key = f"{ACTIVE_KEY_PREFIX}conv-1"
    assert service.redis_client.get(key) is None


def test_release_puts_item_back_to_front(service):
    first = _enqueue(service, query="一")
    _enqueue(service, query="二")

    claimed = service.claim_next("conv-1")
    assert claimed["item"]["id"] == first["id"]

    assert service.release("conv-1", first["id"], claimed["claim_token"]) is True
    assert [item["id"] for item in service.list_items("conv-1")] == [
        first["id"],
        service.list_items("conv-1")[1]["id"],
    ]
    # 重新可认领，且仍是原队首
    reclaimed = service.claim_next("conv-1")
    assert reclaimed["item"]["id"] == first["id"]


def test_remove_processing_item(service):
    _enqueue(service)
    claimed = service.claim_next("conv-1")

    assert service.remove("conv-1", claimed["item"]["id"]) is True
    assert service.count("conv-1") == 0


def test_stale_processing_is_restored(service):
    item = _enqueue(service, query="崩溃前")
    claimed = service.claim_next("conv-1")
    assert claimed is not None

    # 模拟客户端认领后崩溃：把 score 拨回 61s 前
    processing_key = f"agent:chat-queue-processing:conv-1"
    raw = service.redis_client.zrange(processing_key, 0, -1)[0]
    service.redis_client.zadd(
        processing_key, {raw.decode("utf-8"): time.time() - 61}
    )

    restored = service.purge_stale_processing("conv-1")

    assert restored == 1
    items = service.list_items("conv-1")
    assert [row["id"] for row in items] == [item["id"]]
