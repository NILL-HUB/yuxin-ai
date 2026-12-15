"""对话 run 的服务端派发（单一权威）。

背景
----
此前 run 只能由 HTTP 请求创建（`_create_chat_run`）或后台任务唤醒
（`BackgroundTaskWakeService._dispatch_run`）/ 工作项恢复（`_resume_chat_run`）
各自拼一遍 create + delay。本服务把这些收敛为唯一入口，并承担「会话队列的
服务端自动派发」：

- 前端在线时：仍可走客户端认领（非 run 化入口）；
- 无客户端在线时：run 正常结束后由 worker 调用 `dispatch_next_from_queue`，
  自动创建并投递下一条 run，做到「关页面也继续跑」。

串行与防重复
------------
- 会话运行标记 `agent:conv-running:<cid>` 存在时不派发（上一轮尚未收口）；
- `SET NX agent:conv-dispatch:<cid>`（30s）防止多个触发点同时派发；
- 派发失败把队首放回，连续失败 3 次自动暂停队列（避免无限重试烧资源）。

公开应用预览（匿名 service_api 会话）不参与：没有登录身份，无法跨设备管理。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from injector import inject
from redis import Redis

from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .chat_queue_service import ChatQueueService
from .chat_run_service import ChatRunService

logger = logging.getLogger(__name__)

CONVERSATION_RUNNING_KEY_PREFIX = "agent:conv-running:"
DISPATCH_LOCK_PREFIX = "agent:conv-dispatch:"
DISPATCH_LOCK_SECONDS = 30
FAILURE_KEY_PREFIX = "agent:conv-dispatch-failures:"
MAX_CONSECUTIVE_FAILURES = 3

# 服务端可自动派发的 run 化入口：单一权威在 ConversationProfile 注册表。
# 2026-12-15：我的应用 / Web App / 管理端调试均已 run 化（见 run_external_chat），
# 必须在此登记，否则服务端派发会把队首弹回、而前端已禁用客户端认领 → 永久滞留。
from internal.core.agent.conversation_profiles import dispatchable_entry_kinds

DISPATCHABLE_ENTRY_KINDS = set(dispatchable_entry_kinds())


@inject
@dataclass
class ChatRunDispatchService(BaseService):
    """创建并投递 run；run 结束后消费会话队列的下一条。"""

    db: SQLAlchemy
    redis_client: Redis

    # ------------------------------------------------------------------
    # 基础派发
    # ------------------------------------------------------------------
    @staticmethod
    def build_task_payload(
        *,
        query: str,
        conversation_id: str = "",
        image_urls: Optional[list[str]] = None,
        audio_urls: Optional[list[str]] = None,
        video_urls: Optional[list[str]] = None,
        file_urls: Optional[list[str]] = None,
        device_id: Optional[str] = None,
        reasoning_effort: str = "",
        extra: Optional[dict] = None,
    ) -> dict:
        """对话任务 Celery payload 单一构造入口。

        主入口（HTTP）、队列派发、邮件回复、后台唤醒、工作项恢复全部共用本函数，
        避免各入口各维护一份白名单而反复丢字段（历史：file_urls / checkpoint_thread_id
        / email_* 上下文都曾因白名单分叉被静默丢弃）。``extra`` 用于追加/覆盖
        入口特有字段（如 resume/checkpoint_thread_id/email_outbox_id）。
        """
        payload = {
            "query": str(query or ""),
            "conversation_id": str(conversation_id or ""),
            "image_urls": list(image_urls or []),
            "audio_urls": list(audio_urls or []),
            "video_urls": list(video_urls or []),
            "file_urls": list(file_urls or []),
            "device_id": device_id,
            "reasoning_effort": str(reasoning_effort or ""),
            "new_conversation": False,
            "work_item_id": "",
        }
        if extra:
            payload.update(dict(extra))
        return payload

    def dispatch(
        self,
        *,
        account_id: UUID | str,
        conversation_id: str,
        query: str,
        entry_kind: str = "assistant_agent",
        entry_payload: Optional[dict] = None,
        image_urls: Optional[list[str]] = None,
        audio_urls: Optional[list[str]] = None,
        video_urls: Optional[list[str]] = None,
        # 文档附件（2026-12-05 审计补）：外部入口（app_debug / web_app）的
        # schema 都声明了 file_urls，但 dispatch 此前不接收 → 附件在 run 化
        # 入口彻底消失。
        file_urls: Optional[list[str]] = None,
        device_id: Optional[str] = None,
        reasoning_effort: str = "",
        queue_item_id: str = "",
        dispatch_source: str = "api",
        work_item_id: str = "",
        extra_task_payload: Optional[dict] = None,
    ) -> str:
        """创建 run 并投递 Celery，返回 run_id。"""
        account_text = str(account_id or "").strip()
        if not account_text:
            raise RuntimeError("账号为空，无法派发对话任务")
        query = str(query or "")

        run_service = ChatRunService(redis_client=self.redis_client)
        run = run_service.create(account_text, entry_kind=entry_kind)
        run_id = str(run["run_id"])
        run_service.set_request(
            run_id,
            query=query,
            conversation_id=str(conversation_id or ""),
            # 附件与设备绑定一并落进 run status：失败后「从断点继续」要复原它们。
            # 不存的话 resume 只能给空列表，带素材的任务续跑会丢素材
            # （2026-12-05 审计）。
            image_urls=list(image_urls or []),
            audio_urls=list(audio_urls or []),
            video_urls=list(video_urls or []),
            file_urls=list(file_urls or []),
            device_id=device_id,
        )
        run_service.set_dispatch_info(
            run_id,
            dispatch_source=str(dispatch_source or ""),
            queue_item_id=str(queue_item_id or ""),
        )
        extra = {"work_item_id": str(work_item_id or "")}
        if extra_task_payload:
            extra.update(dict(extra_task_payload))
        task_payload = self.build_task_payload(
            query=query,
            conversation_id=conversation_id,
            image_urls=image_urls,
            audio_urls=audio_urls,
            video_urls=video_urls,
            file_urls=file_urls,
            device_id=device_id,
            reasoning_effort=reasoning_effort,
            extra=extra,
        )
        try:
            self.send_run_task(
                run_id=run_id,
                account_text=account_text,
                task_payload=task_payload,
                entry_kind=entry_kind,
                entry_payload=entry_payload,
            )
        except Exception as exc:
            # 投递未确认：run 若留在 queued 会变成僵尸任务（HTTP 调用方只看到 503，
            # 队列派发方会把消息放回队首）。这里统一收口为 failed。
            logger.exception("投递对话 run 失败 run_id=%s", run_id)
            try:
                run_service.finish(run_id, "failed", error="任务队列不可用")
            except Exception:
                logger.warning("标记对话 run 失败失败", run_id=run_id, exc_info=True)
            raise exc
        logger.info(
            "派发对话 run run=%s conversation=%s kind=%s source=%s",
            run_id,
            conversation_id,
            entry_kind,
            dispatch_source,
        )
        return run_id

    @staticmethod
    def send_run_task(
        *,
        run_id: str,
        account_text: str,
        task_payload: dict,
        entry_kind: str = "assistant_agent",
        entry_payload: Optional[dict] = None,
    ) -> None:
        """用 `celery_app.send_task` 显式投递并校验 task_id。

        不能用 `@shared_task` 的 `.delay()`：非 worker 进程中 Proxy 未绑定时会
        静默丢单（2026-12-02 生产实测；`_create_chat_run` 同一根因已改 send_task）。
        """
        from app.http.celery_app import celery_app

        if entry_kind == "assistant_agent":
            task_name = "internal.task.assistant_agent_tasks.run_assistant_agent_chat"
        else:
            task_name = "internal.task.chat_run_tasks.run_external_chat"
            task_payload["entry_kind"] = entry_kind
            task_payload["entry_payload"] = dict(entry_payload or {})
        sent = celery_app.send_task(
            task_name,
            args=[run_id, account_text, task_payload],
            queue="celery",
        )
        if sent is None or not getattr(sent, "id", None):
            raise RuntimeError("send_task 未返回 task_id（投递未确认）")

    # ------------------------------------------------------------------
    # 队列派发（run 结束后由 worker 触发）
    # ------------------------------------------------------------------
    def dispatch_next_from_queue(self, conversation_id: str) -> Optional[dict]:
        """会话空闲且队列未暂停时，派发队首；返回 `{item, run_id}` 或 None。"""
        conversation_id = str(conversation_id or "").strip()
        if not conversation_id:
            return None

        queue_service = ChatQueueService(redis_client=self.redis_client)
        if queue_service.is_paused(conversation_id):
            return None
        try:
            if self.redis_client.exists(
                f"{CONVERSATION_RUNNING_KEY_PREFIX}{conversation_id}"
            ):
                # 上一轮尚未收口（正常情况下 run finish 后 finally 已清除）。
                return None
        except Exception:
            logger.warning(
                "查询会话运行标记失败（跳过本轮派发） conversation=%s",
                conversation_id,
                exc_info=True,
            )
            return None

        lock_key = f"{DISPATCH_LOCK_PREFIX}{conversation_id}"
        if not self.redis_client.set(lock_key, "1", nx=True, ex=DISPATCH_LOCK_SECONDS):
            return None

        item = None
        try:
            item = queue_service.pop_next(conversation_id)
            if item is None:
                return None
            entry_kind = str(item.get("entry_kind") or "assistant_agent")
            if entry_kind not in DISPATCHABLE_ENTRY_KINDS:
                # 尚未 run 化的入口：放回队首，等在线客户端认领（阶段 2 扩展）。
                queue_service.push_front(conversation_id, item)
                return None

            run_id = self.dispatch(
                account_id=str(item.get("created_by") or ""),
                conversation_id=conversation_id,
                query=str(item.get("query") or ""),
                entry_kind=entry_kind,
                entry_payload=dict(item.get("entry_payload") or {}),
                image_urls=list(item.get("image_urls") or []),
                audio_urls=list(item.get("audio_urls") or []),
                video_urls=list(item.get("video_urls") or []),
                # 队列项里的文档附件（2026-12-05 审计补）：
                # enqueue 已存 file_urls，派发不传等于入队时白存。
                file_urls=list(item.get("file_urls") or []),
                device_id=item.get("device_id"),
                reasoning_effort=str(item.get("reasoning_effort") or ""),
                queue_item_id=str(item.get("id") or ""),
                dispatch_source="queue",
            )
        except Exception:
            logger.warning(
                "队列派发失败 conversation=%s item=%s",
                conversation_id,
                (item or {}).get("id"),
                exc_info=True,
            )
            if item is not None:
                queue_service.push_front(conversation_id, item)
            self._record_failure(conversation_id)
            return None
        finally:
            try:
                self.redis_client.delete(lock_key)
            except Exception:
                pass

        self._reset_failures(conversation_id)
        return {"item": item, "run_id": run_id}

    # ------------------------------------------------------------------
    # 连续失败治理
    # ------------------------------------------------------------------
    def _failure_key(self, conversation_id: str) -> str:
        return f"{FAILURE_KEY_PREFIX}{conversation_id}"

    def _record_failure(self, conversation_id: str) -> None:
        try:
            key = self._failure_key(conversation_id)
            count = int(self.redis_client.incr(key))
            self.redis_client.expire(key, 24 * 60 * 60)
            if count >= MAX_CONSECUTIVE_FAILURES:
                ChatQueueService(redis_client=self.redis_client).set_paused(
                    conversation_id, True
                )
                self.redis_client.delete(key)
                logger.warning(
                    "队列连续派发失败 %s 次，已暂停 conversation=%s",
                    count,
                    conversation_id,
                )
        except Exception:
            logger.warning("记录队列派发失败次数失败", exc_info=True)

    def _reset_failures(self, conversation_id: str) -> None:
        try:
            self.redis_client.delete(self._failure_key(conversation_id))
        except Exception:
            pass
