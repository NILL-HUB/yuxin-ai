"""任务会话（task_session）持久投影。

执行态权威仍是 ``SubtaskRegistryService``（Redis）；本服务只把状态变更落成
可查询记录，并为「只读回看 / 按需提升为子会话」提供入口。

硬约束（设计 §4.9.6）：
- 子会话默认不进最近会话列表；
- 子会话消息不写用户日记/长期记忆（由消息入口按 session_kind 过滤）；
- 子会话计费汇总到 root（本服务只记录明细）；
- 父会话删除时级联删除子会话（回收站 purge）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from injector import inject
from sqlalchemy import desc

from internal.extension.redis_extension import redis_client
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .work_item_service import (
    KIND_TASK_SESSION,
    STATE_DONE,
    STATE_FAILED,
    STATE_QUEUED,
    STATE_RUNNING,
    WorkItemService,
)

logger = logging.getLogger(__name__)


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class TaskSessionService(BaseService):
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 写入（由 MultiAgentExecutor / Subtask 执行器调用）
    # ------------------------------------------------------------------
    def register_plan(
        self,
        root_conversation_id: UUID,
        parent_message_id: UUID,
        items: list[Any],
    ) -> None:
        from internal.model import TaskSession

        for item in items:
            task_id = str(getattr(item, "task_id", "") or "").strip()
            if not task_id:
                continue
            exists = (
                self.db.session.query(TaskSession.id)
                .filter(
                    TaskSession.root_conversation_id == root_conversation_id,
                    TaskSession.parent_message_id == parent_message_id,
                    TaskSession.task_id == task_id,
                )
                .first()
            )
            if exists:
                continue
            try:
                session = self.create(
                    TaskSession,
                    root_conversation_id=root_conversation_id,
                    parent_message_id=parent_message_id,
                    task_id=task_id,
                    agent_id=str(getattr(item, "agent_id", "") or "")[:64],
                    agent_name=str(
                        getattr(item, "agent_name", "") or getattr(item, "title", "") or ""
                    )[:128],
                    status="pending",
                )
                self._ensure_work_item(session)
            except Exception:
                logger.debug("注册 task_session 失败 task=%s", task_id, exc_info=True)

    def mark_running(self, root_conversation_id: UUID, parent_message_id: UUID, task_id: str, **fields) -> None:
        self._update(
            root_conversation_id, parent_message_id, task_id,
            status="running", **fields,
        )

    def mark_completed(
        self,
        root_conversation_id: UUID,
        parent_message_id: UUID,
        task_id: str,
        *,
        summary: str = "",
        result: dict | None = None,
        tokens: int = 0,
        cost: float = 0,
    ) -> None:
        self._update(
            root_conversation_id,
            parent_message_id,
            task_id,
            status="completed",
            summary=summary[:4000],
            result_payload=result or {},
            tokens=int(tokens or 0),
            cost=cost,
            ended_at=_utcnow_naive(),
        )

    def mark_failed(self, root_conversation_id: UUID, parent_message_id: UUID, task_id: str, reason: str = "") -> None:
        self._update(
            root_conversation_id,
            parent_message_id,
            task_id,
            status="failed",
            summary=reason[:4000],
            ended_at=_utcnow_naive(),
        )

    def _update(self, root_conversation_id, parent_message_id, task_id, **fields) -> None:
        from internal.model import TaskSession

        try:
            query = self.db.session.query(TaskSession).filter(
                TaskSession.root_conversation_id == root_conversation_id,
                TaskSession.parent_message_id == parent_message_id,
                TaskSession.task_id == str(task_id),
            )
            with self.db.auto_commit():
                query.update(fields, synchronize_session=False)
            self._sync_work_item(
                root_conversation_id,
                parent_message_id,
                task_id,
                status=str(fields.get("status") or ""),
                summary=str(fields.get("summary") or ""),
            )
        except Exception:
            logger.debug("更新 task_session 失败 task=%s", task_id, exc_info=True)

    def _ensure_work_item(self, session) -> None:
        if getattr(session, "work_item_id", None):
            return
        from internal.model import Conversation

        conversation = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == session.root_conversation_id)
            .first()
        )
        if conversation is None:
            return
        work_item = WorkItemService(db=self.db, redis_client=redis_client).create(
            owner_account_id=conversation.created_by,
            kind=KIND_TASK_SESSION,
            ref_id=str(session.id),
            title=str(session.agent_name or session.task_id or "子任务")[:255],
            state=STATE_QUEUED,
            conversation_id=session.root_conversation_id,
            message_id=session.parent_message_id,
            priority="normal",
            assignment={
                "executor_kind": "subtask",
                "task_id": session.task_id,
                "agent_id": session.agent_id or "",
            },
            actor_type="system",
            reason="子任务已登记",
        )
        self.update(session, work_item_id=work_item.id)

    def _sync_work_item(
        self,
        root_conversation_id,
        parent_message_id,
        task_id,
        *,
        status: str,
        summary: str = "",
    ) -> None:
        from internal.model import TaskSession

        mapping = {"running": STATE_RUNNING, "completed": STATE_DONE, "failed": STATE_FAILED}
        target = mapping.get(status)
        if target is None:
            return
        session = (
            self.db.session.query(TaskSession)
            .filter(
                TaskSession.root_conversation_id == root_conversation_id,
                TaskSession.parent_message_id == parent_message_id,
                TaskSession.task_id == str(task_id),
            )
            .first()
        )
        if session is None or not getattr(session, "work_item_id", None):
            return
        try:
            WorkItemService(db=self.db, redis_client=redis_client).transition(
                session.work_item_id,
                target,
                f"子任务状态：{status}",
                summary=summary or None,
                actor_type="system",
            )
        except Exception:
            logger.debug("同步 task_session 工作项失败 task=%s", task_id, exc_info=True)

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def list_tasks(
        self, root_conversation_id: UUID, parent_message_id: UUID | None = None
    ) -> list[dict[str, Any]]:
        from internal.model import TaskSession

        query = self.db.session.query(TaskSession).filter(
            TaskSession.root_conversation_id == root_conversation_id
        )
        if parent_message_id is not None:
            query = query.filter(TaskSession.parent_message_id == parent_message_id)
        rows = query.order_by(TaskSession.created_at.asc()).all()
        return [
            {
                "id": str(row.id),
                "task_id": row.task_id,
                "agent_id": row.agent_id,
                "agent_name": row.agent_name,
                "status": row.status,
                "summary": row.summary,
                "child_conversation_id": (
                    str(row.child_conversation_id) if row.child_conversation_id else None
                ),
                "depth": row.depth,
                "tokens": row.tokens,
                "cost": float(row.cost or 0),
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "ended_at": row.ended_at.isoformat() if row.ended_at else None,
                "result_payload": row.result_payload or {},
            }
            for row in rows
        ]

    def get_task(self, root_conversation_id: UUID, task_session_id: UUID):
        from internal.model import TaskSession

        return (
            self.db.session.query(TaskSession)
            .filter(
                TaskSession.id == task_session_id,
                TaskSession.root_conversation_id == root_conversation_id,
            )
            .first()
        )

    # ------------------------------------------------------------------
    # 提升
    # ------------------------------------------------------------------
    def detach(self, root_conversation_id: UUID, task_session_id: UUID) -> dict[str, Any]:
        """幂等提升为子会话；返回 ``{conversation_id, created}``。"""
        from internal.model import Conversation, TaskSession

        task = self.get_task(root_conversation_id, task_session_id)
        if task is None:
            raise ValueError("task not found")
        if task.child_conversation_id:
            return {
                "conversation_id": str(task.child_conversation_id),
                "created": False,
            }
        root = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == root_conversation_id)
            .first()
        )
        if root is None:
            raise ValueError("root conversation not found")
        depth = int(root.depth or 0) + 1
        if depth > 2:
            raise ValueError("nesting depth exceeded")
        child = self.create(
            Conversation,
            app_id=root.app_id,
            name=f"任务：{task.agent_name or task.task_id}"[:255],
            created_by=root.created_by,
            invoke_from=root.invoke_from,
            parent_conversation_id=root.id,
            root_conversation_id=root.root_conversation_id or root.id,
            session_kind="sub_agent",
            depth=depth,
        )
        with self.db.auto_commit():
            self.db.session.query(TaskSession).filter(TaskSession.id == task.id).update(
                {"child_conversation_id": child.id}, synchronize_session=False
            )
        # 已完成任务手动提升时补写结果，避免子会话打开是空的（自动提升路径已写）。
        if str(task.status or "") == "completed":
            task.child_conversation_id = child.id
            self.append_result_to_child(
                task,
                task.result_payload or {},
                description=task.agent_name or task.task_id,
            )
        return {"conversation_id": str(child.id), "created": True}

    def append_result_to_child(self, task, result: dict[str, Any], description: str = "") -> None:
        """detach 后把任务说明与结果写入子会话，供只读回看。"""
        from internal.model import Conversation, Message

        child_id = getattr(task, "child_conversation_id", None)
        if not child_id:
            return
        child = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == child_id)
            .first()
        )
        if child is None:
            return
        try:
            self.create(
                Message,
                app_id=child.app_id,
                conversation_id=child.id,
                invoke_from="sub_agent",
                created_by=child.created_by,
                query=description or task.agent_name or task.task_id,
                answer=str(result.get("answer") or ""),
                status="normal",
            )
            self.bump_child_message_seq(child)
        except Exception:
            logger.debug("写入子会话结果失败", exc_info=True)

    def bump_child_message_seq(self, child) -> None:
        try:
            from internal.model import Conversation
            from sqlalchemy import func

            with self.db.auto_commit():
                self.db.session.query(Conversation).filter(
                    Conversation.id == child.id
                ).update(
                    {Conversation.message_seq: func.coalesce(Conversation.message_seq, 0) + 1},
                    synchronize_session=False,
                )
        except Exception:
            pass
