"""对话排队队列（单一权威）：运行中插话的「排队等待」落服务端 Redis。

为什么在服务端
--------------
队列必须跨设备/跨入口可见可管理（电脑上排的队，手机也要能看/删/继续），
因此不能只存在某个客户端的 localStorage。

驱动模型
--------
服务端只负责**存储、暂停标记与原子认领**；下一条由「打开着该会话的前端」
认领后走各入口现有发送链路。这样流式渲染、计费、工具确认全部复用，
不需要为「自动派发」再造一套 run 渲染管线。

Redis 结构（均带 TTL，避免无界增长）
------------------------------------
- ``agent:chat-queue:<conversation_id>``            list，队列项 JSON（RPUSH 入队 / LPOP 出队 = FIFO）
- ``agent:chat-queue-processing:<conversation_id>`` zset，已认领未确认项，score=认领时间
- ``agent:chat-queue-paused:<conversation_id>``     string，``1`` = 用户停止后暂停
- ``agent:chat-queue-active:<conversation_id>``     string，认领锁（防多端同时消费），TTL 600s

并发语义
--------
- ``claim_next`` 用 ``SET NX`` 抢 active 锁后才出队，保证同一时刻只有一个客户端消费；
- 认领项进入 processing zset，客户端发送成功后 ``ack``、失败 ``release``（回队首）；
- 客户端崩溃导致既不 ack 也不 release：超过 60s 由 ``purge_stale_processing`` 回队首。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional
from uuid import UUID, uuid4

from injector import inject
from redis import Redis

logger = logging.getLogger(__name__)

QUEUE_KEY_PREFIX = "agent:chat-queue:"
PROCESSING_KEY_PREFIX = "agent:chat-queue-processing:"
PAUSED_KEY_PREFIX = "agent:chat-queue-paused:"
ACTIVE_KEY_PREFIX = "agent:chat-queue-active:"

# 单会话队列上限。用户语义是「不限条数」（可连续排多个），这里的 100 只是
# 防误刷/防无限增长的安全阈值，不是产品配额。
MAX_ITEMS = 100
QUEUE_TTL_SECONDS = 7 * 24 * 60 * 60
ACTIVE_TTL_SECONDS = 10 * 60
STALE_PROCESSING_SECONDS = 60


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    return str(value)


class ChatQueueFullError(Exception):
    """队列达到安全上限。"""


@inject
@dataclass
class ChatQueueService:
    """对话排队队列的读写、暂停与原子认领。"""

    redis_client: Redis

    # ------------------------------------------------------------------
    # key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _queue_key(conversation_id: str) -> str:
        return f"{QUEUE_KEY_PREFIX}{conversation_id}"

    @staticmethod
    def _processing_key(conversation_id: str) -> str:
        return f"{PROCESSING_KEY_PREFIX}{conversation_id}"

    @staticmethod
    def _paused_key(conversation_id: str) -> str:
        return f"{PAUSED_KEY_PREFIX}{conversation_id}"

    @staticmethod
    def _active_key(conversation_id: str) -> str:
        return f"{ACTIVE_KEY_PREFIX}{conversation_id}"

    # ------------------------------------------------------------------
    # item helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _dump(item: dict) -> str:
        return json.dumps(item, ensure_ascii=False)

    @staticmethod
    def _load(raw: Any) -> Optional[dict]:
        try:
            item = json.loads(_decode(raw))
        except (TypeError, ValueError):
            return None
        return item if isinstance(item, dict) else None

    def _processing_items(self, conversation_id: str) -> list[dict]:
        rows = self.redis_client.zrange(
            self._processing_key(conversation_id), 0, -1
        )
        items: list[dict] = []
        for raw in rows or []:
            item = self._load(raw)
            if item is not None:
                items.append(item)
        return items

    # ------------------------------------------------------------------
    # enqueue / list / remove
    # ------------------------------------------------------------------

    def _signal_queue_changed(
        self, account_id: str, conversation_id: str, reason: str = ""
    ) -> None:
        """队列变化 → 通知同账号各端唤醒队列刷新（失败静默）。

        前端队列轮询已降级为低频兜底（见 ``use-chat-queue``），入队/出队/
        认领后立即推送一次，避免用户等待下一个轮询周期。
        """
        if not str(account_id or "").strip():
            return
        try:
            from internal.service.realtime_signal_service import (
                SIGNAL_CHAT_QUEUE,
                publish_realtime_signal,
            )

            publish_realtime_signal(
                account_id,
                SIGNAL_CHAT_QUEUE,
                {"conversation_id": str(conversation_id or ""), "reason": reason},
            )
        except Exception:  # noqa: BLE001
            pass

    def enqueue(
        self,
        conversation_id: str,
        account_id: UUID | str,
        *,
        query: str,
        image_urls: Optional[list[str]] = None,
        audio_urls: Optional[list[str]] = None,
        video_urls: Optional[list[str]] = None,
        # 文档附件（2026-12-05 审计补）：主入口已支持 file_urls，但排队路径
        # 不接收 → 用户带 PDF 选择「排队等待」时文档被静默丢弃。
        file_urls: Optional[list[str]] = None,
        device_id: Optional[str] = None,
        reasoning_effort: str = "",
        entry_kind: str = "assistant_agent",
        entry_payload: Optional[dict] = None,
    ) -> dict:
        """追加一条排队消息（FIFO 尾部）。

        ``entry_kind`` / ``entry_payload`` 由后端按请求来源补全（前端不传），
        服务端派发时据此选择执行器。
        """
        conversation_id = str(conversation_id)
        text = str(query or "").strip()
        if not text:
            raise ValueError("排队消息不能为空")

        queue_key = self._queue_key(conversation_id)
        existing = int(self.redis_client.llen(queue_key) or 0) + len(
            self._processing_items(conversation_id)
        )
        if existing >= MAX_ITEMS:
            raise ChatQueueFullError(
                f"排队消息已达上限（{MAX_ITEMS} 条），请先等待或删除部分消息"
            )

        item = {
            "id": str(uuid4()),
            "conversation_id": conversation_id,
            "query": text,
            "image_urls": [str(url) for url in (image_urls or []) if str(url).strip()],
            "audio_urls": [str(url) for url in (audio_urls or []) if str(url).strip()],
            "video_urls": [str(url) for url in (video_urls or []) if str(url).strip()],
            "file_urls": [str(url) for url in (file_urls or []) if str(url).strip()],
            "device_id": str(device_id) if device_id else None,
            "reasoning_effort": str(reasoning_effort or ""),
            "entry_kind": str(entry_kind or "assistant_agent"),
            "entry_payload": dict(entry_payload or {}),
            "created_by": str(account_id),
            "created_at": _now_iso(),
        }
        self.redis_client.rpush(queue_key, self._dump(item))
        self.redis_client.expire(queue_key, QUEUE_TTL_SECONDS)
        self._signal_queue_changed(str(account_id), conversation_id, "enqueued")
        return item

    def pop_next(self, conversation_id: str) -> Optional[dict]:
        """服务端派发用：暂停中不出队，否则取队首（不走客户端 claim 锁）。"""
        conversation_id = str(conversation_id)
        if self.is_paused(conversation_id):
            return None
        raw = self.redis_client.lpop(self._queue_key(conversation_id))
        if raw is None:
            return None
        item = self._load(raw)
        if item is not None:
            self._signal_queue_changed(
                str(item.get("created_by") or ""), conversation_id, "popped"
            )
        return item

    def push_front(self, conversation_id: str, item: dict) -> bool:
        """派发失败时把队列项放回队首（LPUSH，与 pop_next 的 LPOP 对齐）。"""
        conversation_id = str(conversation_id)
        if not isinstance(item, dict) or not item.get("id"):
            return False
        self.redis_client.lpush(self._queue_key(conversation_id), self._dump(item))
        self.redis_client.expire(self._queue_key(conversation_id), QUEUE_TTL_SECONDS)
        self._signal_queue_changed(
            str(item.get("created_by") or ""), conversation_id, "requeued"
        )
        return True

    def list_items(self, conversation_id: str) -> list[dict]:
        """按 FIFO 顺序返回待发送项（队首=下一条要发的）。"""
        conversation_id = str(conversation_id)
        rows = self.redis_client.lrange(self._queue_key(conversation_id), 0, -1) or []
        items: list[dict] = []
        for raw in rows:
            item = self._load(raw)
            if item is not None:
                items.append(item)
        return items

    def remove(self, conversation_id: str, item_id: str) -> bool:
        """删除一条排队消息（任意在线端均可操作）。"""
        conversation_id = str(conversation_id)
        item_id = str(item_id or "").strip()
        if not item_id:
            return False
        queue_key = self._queue_key(conversation_id)
        removed = False
        for raw in self.redis_client.lrange(queue_key, 0, -1) or []:
            item = self._load(raw)
            if item is None or str(item.get("id") or "") != item_id:
                continue
            # LREM 需要精确匹配原始字符串；用 count=1 只删一条。
            self.redis_client.lrem(queue_key, 1, raw)
            removed = True
            break
        if removed:
            return True
        # 也可能正处于「已认领未确认」态：允许取消，避免卡在 processing。
        return self._remove_processing(conversation_id, item_id)

    def clear(self, conversation_id: str) -> int:
        """清空待发送队列（processing 中的在途项保留，避免打断已发出的请求）。"""
        conversation_id = str(conversation_id)
        count = int(self.redis_client.llen(self._queue_key(conversation_id)) or 0)
        self.redis_client.delete(self._queue_key(conversation_id))
        return count

    def count(self, conversation_id: str) -> int:
        conversation_id = str(conversation_id)
        return int(self.redis_client.llen(self._queue_key(conversation_id)) or 0) + len(
            self._processing_items(conversation_id)
        )

    # ------------------------------------------------------------------
    # pause
    # ------------------------------------------------------------------

    def set_paused(self, conversation_id: str, paused: bool) -> bool:
        conversation_id = str(conversation_id)
        key = self._paused_key(conversation_id)
        if paused:
            self.redis_client.setex(key, QUEUE_TTL_SECONDS, "1")
        else:
            self.redis_client.delete(key)
        return bool(paused)

    def is_paused(self, conversation_id: str) -> bool:
        conversation_id = str(conversation_id)
        return bool(self.redis_client.exists(self._paused_key(conversation_id)))

    # ------------------------------------------------------------------
    # claim / ack / release
    # ------------------------------------------------------------------

    def _remove_processing(self, conversation_id: str, item_id: str) -> bool:
        processing_key = self._processing_key(conversation_id)
        for raw in self.redis_client.zrange(processing_key, 0, -1) or []:
            item = self._load(raw)
            if item is None or str(item.get("id") or "") != item_id:
                continue
            self.redis_client.zrem(processing_key, raw)
            return True
        return False

    def _release_active(self, conversation_id: str, token: str) -> None:
        key = self._active_key(conversation_id)
        try:
            current = self.redis_client.get(key)
        except Exception:  # pragma: no cover - 锁清理失败不影响主流程
            current = None
        if current is None or _decode(current) == token:
            self.redis_client.delete(key)

    def purge_stale_processing(self, conversation_id: str) -> int:
        """把认领后超时未 ack 的项放回队首（客户端崩溃/断网兜底）。"""
        conversation_id = str(conversation_id)
        processing_key = self._processing_key(conversation_id)
        deadline = time.time() - STALE_PROCESSING_SECONDS
        stale = self.redis_client.zrangebyscore(processing_key, 0, deadline) or []
        restored = 0
        for raw in stale:
            item = self._load(raw)
            self.redis_client.zrem(processing_key, raw)
            if item is None:
                continue
            # 放回队首：LPUSH 到 list 头部（出队是 LPOP）。
            self.redis_client.lpush(self._queue_key(conversation_id), self._dump(item))
            restored += 1
        if restored:
            self.redis_client.expire(
                self._queue_key(conversation_id), QUEUE_TTL_SECONDS
            )
        # 不在这里释放 active 锁：锁可能属于另一个正在发送的客户端，
        # 僵尸锁由 TTL（10 分钟）自然过期。
        return restored

    def claim_next(self, conversation_id: str) -> Optional[dict]:
        """原子认领队首（返回 ``{item, claim_token}``；队列空/暂停/已被他人认领则 None）。

        多端同时触发时，``SET NX`` 保证只有一个客户端进入；出队与 processing
        写入在同一锁内完成。
        """
        conversation_id = str(conversation_id)
        self.purge_stale_processing(conversation_id)
        if self.is_paused(conversation_id):
            return None

        token = str(uuid4())
        if not self.redis_client.set(
            self._active_key(conversation_id),
            token,
            nx=True,
            ex=ACTIVE_TTL_SECONDS,
        ):
            return None

        queue_key = self._queue_key(conversation_id)
        raw = self.redis_client.lpop(queue_key)
        if raw is None:
            self._release_active(conversation_id, token)
            return None
        item = self._load(raw)
        if item is None:
            # 损坏项直接丢弃，并释放锁
            self._release_active(conversation_id, token)
            return None

        self.redis_client.zadd(
            self._processing_key(conversation_id), {self._dump(item): time.time()}
        )
        try:
            self.redis_client.expire(
                self._processing_key(conversation_id), QUEUE_TTL_SECONDS
            )
        except Exception:  # pragma: no cover
            pass
        self._signal_queue_changed(
            str(item.get("created_by") or ""), conversation_id, "claimed"
        )
        return {"item": item, "claim_token": token}

    def ack(self, conversation_id: str, item_id: str, claim_token: str = "") -> bool:
        """确认已成功发起（从 processing 移除并释放 active 锁）。"""
        conversation_id = str(conversation_id)
        removed = self._remove_processing(conversation_id, item_id)
        self._release_active(conversation_id, str(claim_token or ""))
        return removed

    def release(
        self, conversation_id: str, item_id: str, claim_token: str = ""
    ) -> bool:
        """发送失败时把认领项放回队首，并释放 active 锁。"""
        conversation_id = str(conversation_id)
        processing_key = self._processing_key(conversation_id)
        restored = False
        for raw in self.redis_client.zrange(processing_key, 0, -1) or []:
            item = self._load(raw)
            if item is None or str(item.get("id") or "") != item_id:
                continue
            self.redis_client.zrem(processing_key, raw)
            self.redis_client.lpush(self._queue_key(conversation_id), raw)
            self.redis_client.expire(
                self._queue_key(conversation_id), QUEUE_TTL_SECONDS
            )
            restored = True
            break
        self._release_active(conversation_id, str(claim_token or ""))
        return restored
