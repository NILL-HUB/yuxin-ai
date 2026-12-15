"""后台子任务完成后的父会话唤醒（对齐 ZCode 的 idle wake 语义）。

为什么需要：多代理协调器跑在独立线程里。父 run 因异常/超时/进程边界提前结束时，
子任务可能仍在后台跑完；结果只落在 ``task_session.result_payload``，父会话没有任何
人消费它——用户看不到结果，也不知道任务已经结束。

本服务负责：
1. 找出该父消息下「已终态但未通知」的子任务；
2. 父 run 已结束（不在活跃 run 集合）时，发起一次新的 chat run，把结果作为
   ``[后台任务完成]`` 输入交回主代理继续处理（UI 上是一条真实消息，透明可追溯）；
3. 幂等：同一父消息只唤醒一次；已通知的子任务写入 ``notified``，不会重复注入。

不负责：运行中的实时消息注入（见 ``resume_task``：完成后追加一轮）、跨进程任务恢复。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from injector import inject
from redis import Redis

from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .chat_run_service import ChatRunService

logger = logging.getLogger(__name__)

_WAKE_LOCK_KEY = "agent:bgwake:parent:"
_WAKE_LOCK_TTL_SECONDS = 3600
_MAX_RESULTS_IN_PROMPT = 5
_MAX_RESULT_CHARS = 1200


@inject
@dataclass
class BackgroundTaskWakeService(BaseService):
    db: SQLAlchemy
    redis_client: Redis

    # ------------------------------------------------------------------
    # 唤醒父会话
    # ------------------------------------------------------------------
    def maybe_wake(self, *, conversation_id: str, parent_message_id: str) -> bool:
        """父 run 已结束且有未通知的子任务结果时，发起一次续跑。"""
        conversation_id = str(conversation_id or "").strip()
        parent_message_id = str(parent_message_id or "").strip()
        if not conversation_id or not parent_message_id:
            return False
        try:
            pending = self._unnotified_terminal_tasks(parent_message_id)
            if not pending:
                return False
            if self._parent_answer_ready(parent_message_id):
                # 父回复已经生成（正常完成）：子任务结果已由协调器聚合进主答案，
                # 不能再发起一次「后台任务完成」醒（否则主答案之后又冒出空回复）。
                self._mark_notified(pending, "")
                return False
            if self._is_parent_active(parent_message_id):
                # 父 run 还在跑：结果由协调器/父代理自己消费，避免双份。
                return False
            if not self._acquire_once(parent_message_id):
                return False
            from internal.model import Conversation

            conversation = (
                self.db.session.query(Conversation)
                .filter(Conversation.id == UUID(conversation_id))
                .one_or_none()
            )
            if conversation is None or conversation.created_by is None:
                return False
            text = self._build_wake_query(pending)
            run_id = self._dispatch_run(
                account_id=str(conversation.created_by),
                conversation_id=conversation_id,
                text=text,
            )
            self._mark_notified(pending, run_id)
            logger.info(
                "后台任务完成唤醒父会话 conversation=%s parent=%s tasks=%d run=%s",
                conversation_id,
                parent_message_id,
                len(pending),
                run_id,
            )
            return True
        except Exception:
            logger.warning(
                "后台任务完成唤醒失败 conversation=%s parent=%s",
                conversation_id,
                parent_message_id,
                exc_info=True,
            )
            return False

    # ------------------------------------------------------------------
    # 从子会话恢复 / 追加消息后继续
    # ------------------------------------------------------------------
    def resume_task(
        self,
        *,
        task_session_id: str,
        account=None,
        instruction: str = "",
    ) -> dict[str, Any]:
        """在一个子任务的子会话里发起新一轮执行（对齐 ZCode /tasks resume）。

        - 没有子会话时先提升（detach）出子会话；
        - ``instruction`` 非空时作为用户补充指令（运行中消息在完成后生效）；
        - 返回 ``{ok, run_id, conversation_id, error}``。
        """
        from internal.service.task_session_service import TaskSessionService

        try:
            from internal.model import TaskSession

            task = (
                self.db.session.query(TaskSession)
                .filter(TaskSession.id == UUID(str(task_session_id)))
                .one_or_none()
            )
        except Exception:
            task = None
        if task is None:
            return {"ok": False, "error": "子任务不存在"}
        if task.status in ("pending", "running"):
            return {"ok": False, "error": "任务仍在运行，请先终止或等待其结束"}
        root_id = task.root_conversation_id
        try:
            task_service = TaskSessionService(db=self.db)
            if not task.child_conversation_id:
                task_service.detach(root_id, task.id)
                from internal.model import TaskSession

                task = (
                    self.db.session.query(TaskSession)
                    .filter(TaskSession.id == task.id)
                    .one_or_none()
                )
        except Exception:
            logger.warning("提升子会话失败 task=%s", task_session_id, exc_info=True)
        child_id = str(getattr(task, "child_conversation_id", "") or "")
        if not child_id:
            return {"ok": False, "error": "无法创建子会话"}

        title = str(task.agent_name or task.summary or "子任务").strip()
        instruction = str(instruction or "").strip()
        # 运行中排队的消息在本次续跑生效（ZCode 的 message 也是下一轮消费）。
        queued = self.take_pending_messages(str(task_session_id))
        prompt = (
            f"[继续子任务] {title}\n\n"
            f"原任务说明：{str(task.summary or '')[:2000]}\n\n"
        )
        if queued:
            prompt += "用户补充消息：\n" + "\n".join(queued) + "\n\n"
        if instruction:
            prompt += f"用户补充：{instruction[:4000]}\n\n"
        prompt += "请基于当前子会话的上下文继续完成，并把最终结果完整给出。"
        account_id = str(getattr(account, "id", "") or "")
        if not account_id:
            # 自动恢复（巡检/进程重启）没有账号上下文：从根会话取创建者。
            from internal.model import Conversation

            try:
                conversation = (
                    self.db.session.query(Conversation)
                    .filter(Conversation.id == task.root_conversation_id)
                    .one_or_none()
                )
                account_id = str(getattr(conversation, "created_by", "") or "")
            except Exception:
                logger.debug("读取子任务所属账号失败 task=%s", task_session_id, exc_info=True)
        try:
            run_id = self._dispatch_run(
                account_id=account_id,
                conversation_id=child_id,
                text=prompt,
            )
        except Exception as exc:
            return {"ok": False, "error": f"发起续跑失败：{exc}"}
        # 已消费的排队消息清空
        payload = dict(task.result_payload or {})
        if payload.get("pending_messages"):
            payload["pending_messages"] = []
            try:
                task.result_payload = payload
                self.db.session.add(task)
                self.db.session.commit()
            except Exception:
                self.db.session.rollback()
        return {"ok": True, "run_id": run_id, "conversation_id": child_id}

    # ------------------------------------------------------------------
    # 运行中消息（完成后生效，而非实时打断）
    # ------------------------------------------------------------------
    def queue_message(self, *, task_session_id: str, message: str) -> dict[str, Any]:
        text = str(message or "").strip()
        if not text:
            return {"ok": False, "error": "消息不能为空"}
        try:
            from internal.model import TaskSession

            task = (
                self.db.session.query(TaskSession)
                .filter(TaskSession.id == UUID(str(task_session_id)))
                .one_or_none()
            )
        except Exception:
            task = None
        if task is None:
            return {"ok": False, "error": "子任务不存在"}
        payload = dict(task.result_payload or {})
        queued = list(payload.get("pending_messages") or [])
        queued.append({"text": text[:4000], "queued_at": _now_iso()})
        payload["pending_messages"] = queued[-10:]
        try:
            task.result_payload = payload
            self.db.session.add(task)
            self.db.session.commit()
        except Exception:
            self.db.session.rollback()
            return {"ok": False, "error": "保存消息失败"}
        return {"ok": True, "queued": len(payload["pending_messages"])}

    def take_pending_messages(self, task_session_id: str) -> list[str]:
        """任务执行前取走排队消息（供 resume/下一轮使用）。"""
        try:
            from internal.model import TaskSession

            task = (
                self.db.session.query(TaskSession)
                .filter(TaskSession.id == UUID(str(task_session_id)))
                .one_or_none()
            )
        except Exception:
            return []
        if task is None:
            return []
        payload = dict(task.result_payload or {})
        queued = list(payload.get("pending_messages") or [])
        if not queued:
            return []
        payload["pending_messages"] = []
        try:
            task.result_payload = payload
            self.db.session.add(task)
            self.db.session.commit()
        except Exception:
            self.db.session.rollback()
            return []
        return [str(item.get("text") or "") for item in queued if item.get("text")]

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _unnotified_terminal_tasks(self, parent_message_id: str) -> list[TaskSession]:
        from internal.model import TaskSession

        try:
            parent_uuid = UUID(str(parent_message_id))
        except (ValueError, TypeError, AttributeError):
            # 外部/测试调用可能传非 UUID 标识：没有对应消息就不可能有可唤醒的任务。
            return []
        rows = (
            self.db.session.query(TaskSession)
            .filter(
                TaskSession.parent_message_id == parent_uuid,
                TaskSession.status.in_(("completed", "failed", "lost", "cancelled")),
            )
            .all()
        )
        return [
            row
            for row in rows
            if not bool((row.result_payload or {}).get("notified"))
        ]

    def _is_parent_active(self, parent_message_id: str) -> bool:
        try:
            active = ChatRunService(redis_client=self.redis_client).list_active_message_ids()
        except Exception:
            logger.debug("读取活跃 run 失败，按已结束处理", exc_info=True)
            return False
        return parent_message_id in active

    def _parent_answer_ready(self, parent_message_id: str) -> bool:
        """父消息是否已有最终答复（正常完成）；有则说明结果已被主代理消费。"""
        from internal.model import Message

        try:
            row = (
                self.db.session.query(Message)
                .filter(Message.id == UUID(str(parent_message_id)))
                .one_or_none()
            )
        except Exception:
            return False
        return bool(row is not None and str(getattr(row, "answer", "") or "").strip())

    def _acquire_once(self, parent_message_id: str) -> bool:
        try:
            return bool(
                self.redis_client.set(
                    f"{_WAKE_LOCK_KEY}{parent_message_id}",
                    "1",
                    nx=True,
                    ex=_WAKE_LOCK_TTL_SECONDS,
                )
            )
        except Exception:
            logger.debug("唤醒去重锁写入失败（继续执行）", exc_info=True)
            return True

    @staticmethod
    def _result_text(task: TaskSession) -> str:
        payload = task.result_payload or {}
        answer = str(payload.get("answer") or "").strip()
        if not answer:
            answer = str(task.summary or "").strip()
        return answer[:_MAX_RESULT_CHARS]

    def _build_wake_query(self, tasks: list[TaskSession]) -> str:
        lines = [
            "[后台任务完成] 以下子代理已经结束。请把结果整合进给用户的答复；"
            "如果失败，说明原因并给出可执行的下一步。",
        ]
        for index, task in enumerate(tasks[:_MAX_RESULTS_IN_PROMPT], start=1):
            title = str(task.agent_name or task.summary or f"子任务 {task.task_id}").strip()
            status = str(task.status or "")
            text = self._result_text(task)
            line = f"{index}. 「{title[:80]}」{_STATUS_LABELS.get(status, status)}"
            if text:
                line += f"：{text}"
            lines.append(line)
        if len(tasks) > _MAX_RESULTS_IN_PROMPT:
            lines.append(f"（其余 {len(tasks) - _MAX_RESULTS_IN_PROMPT} 个任务结果可在任务坞查看）")
        return "\n".join(lines)

    def _dispatch_run(self, *, account_id: str, conversation_id: str, text: str) -> str:
        if not account_id:
            raise RuntimeError("账号为空，无法发起续跑")
        from internal.service.chat_run_dispatch_service import (
            ChatRunDispatchService,
        )

        dispatcher = ChatRunDispatchService(
            db=self.db, redis_client=self.redis_client
        )
        return dispatcher.dispatch(
            account_id=str(account_id),
            conversation_id=conversation_id,
            query=text,
            entry_kind="assistant_agent",
            dispatch_source="background_wake",
            extra_task_payload={"new_conversation": False},
        )

    def _mark_notified(self, tasks: list[TaskSession], run_id: str) -> None:
        try:
            for task in tasks:
                payload = dict(task.result_payload or {})
                payload["notified"] = True
                payload["notified_at"] = _now_iso()
                payload["wake_run_id"] = run_id
                task.result_payload = payload
                self.db.session.add(task)
            self.db.session.commit()
        except Exception:
            self.db.session.rollback()
            logger.warning("标记后台任务已通知失败", exc_info=True)


_STATUS_LABELS = {
    "completed": "已完成",
    "failed": "失败",
    "lost": "已中断",
    "cancelled": "已取消",
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
