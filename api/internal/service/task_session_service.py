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
from .work_item_labels import describe_task_session_transition
from .work_item_service import (
    KIND_TASK_SESSION,
    STATE_CANCELLED,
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
        # 重新运行（重试/继续）时清除上一次的通知标记，否则新结果永远不会唤醒父会话；
        # 运行中排队的消息保留，等这一轮结束再消费。
        try:
            from internal.model import TaskSession

            row = (
                self.db.session.query(TaskSession)
                .filter(
                    TaskSession.root_conversation_id == root_conversation_id,
                    TaskSession.parent_message_id == parent_message_id,
                    TaskSession.task_id == str(task_id),
                )
                .first()
            )
            if row is not None:
                payload = dict(row.result_payload or {})
                for key in ("notified", "notified_at", "wake_run_id"):
                    payload.pop(key, None)
                fields["result_payload"] = payload
        except Exception:
            logger.debug("清理子任务通知标记失败 task=%s", task_id, exc_info=True)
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
        # 合并而不是覆盖：运行中排队的消息（pending_messages）与通知元数据
        # 必须活到任务结束之后，否则「继续」无法消费用户补充（2026-11-15）。
        existing_payload: dict = {}
        try:
            from internal.model import TaskSession

            row = (
                self.db.session.query(TaskSession)
                .filter(
                    TaskSession.root_conversation_id == root_conversation_id,
                    TaskSession.parent_message_id == parent_message_id,
                    TaskSession.task_id == str(task_id),
                )
                .first()
            )
            if row is not None and isinstance(row.result_payload, dict):
                existing_payload = dict(row.result_payload)
        except Exception:
            logger.debug("读取子任务既有结果失败 task=%s", task_id, exc_info=True)
        self._update(
            root_conversation_id,
            parent_message_id,
            task_id,
            status="completed",
            summary=summary[:4000],
            result_payload={**existing_payload, **(result or {})},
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

    def mark_cancelled(
        self, root_conversation_id: UUID, parent_message_id: UUID, task_id: str, reason: str = ""
    ) -> None:
        self._update(
            root_conversation_id,
            parent_message_id,
            task_id,
            status="cancelled",
            summary=reason[:4000],
            ended_at=_utcnow_naive(),
        )

    def finish_message(
        self,
        root_conversation_id: UUID,
        parent_message_id: UUID,
        *,
        status: str = "cancelled",
        reason: str = "",
    ) -> int:
        """把某一轮主消息下所有未终态的子任务批量收尾，返回收尾条数。

        生命周期契约（2026-11-15）：主 run 是子任务的 owner。主 run 无论正常
        结束、异常、用户停止还是超时，都必须调用本方法——否则执行线程一旦被
        遗弃（daemon 线程 / Celery 进程退出），task_session 会永久停在
        pending/running，任务坞里就成了「跑了几百小时的僵尸子代理」。
        """
        from internal.model import TaskSession

        final_status = (
            status
            if status in {"cancelled", "failed", "completed", "lost"}
            else "cancelled"
        )
        try:
            query = self.db.session.query(TaskSession).filter(
                TaskSession.root_conversation_id == root_conversation_id,
                TaskSession.parent_message_id == parent_message_id,
                TaskSession.status.in_(("pending", "running")),
            )
            rows = query.all()
            if not rows:
                return 0
            with self.db.auto_commit():
                query.update(
                    {
                        "status": final_status,
                        "summary": reason[:4000],
                        "ended_at": _utcnow_naive(),
                    },
                    synchronize_session=False,
                )
            for row in rows:
                self._sync_work_item(
                    root_conversation_id,
                    parent_message_id,
                    row.task_id,
                    status=final_status,
                    summary=reason,
                )
            logger.info(
                "子任务收尾 root=%s message=%s status=%s count=%d",
                root_conversation_id,
                parent_message_id,
                final_status,
                len(rows),
            )
            return len(rows)
        except Exception:
            logger.warning(
                "批量收尾子任务失败 root=%s message=%s",
                root_conversation_id,
                parent_message_id,
                exc_info=True,
            )
            return 0

    def sweep_orphans(
        self,
        active_message_ids: set[str] | None = None,
        *,
        grace_seconds: int = 300,
    ) -> int:
        """巡检兜底：把「主任务已结束、子任务却仍在 pending/running」的记录收敛为 lost。

        判定只看**所有者是否还有活跃 run**（``active_message_ids`` 是当前确实在跑的
        主消息集合），不按运行时长——长程任务可以合法地跑很久（ZCode 的 background
        subagent 同样没有硬超时，只有无进展提醒）。孤儿判定为 ``lost`` 而不是 failed：
        执行进程已经不在，但已有的子会话与部分结果应保留可回查。

        ``grace_seconds`` 只用于避开「run 刚创建、尚未登记进活跃集合」的极小窗口，
        不是任务时长上限（长任务不会因它被清理）。
        """
        from datetime import timedelta

        from internal.model import TaskSession

        active = {str(item) for item in (active_message_ids or set())}
        try:
            query = self.db.session.query(TaskSession).filter(
                TaskSession.status.in_(("pending", "running")),
                TaskSession.created_at
                < _utcnow_naive() - timedelta(seconds=max(0, int(grace_seconds))),
            )
            if active:
                query = query.filter(
                    ~TaskSession.parent_message_id.in_(
                        [UUID(message_id) for message_id in active]
                    )
                )
            count = query.count()
            if not count:
                return 0
            with self.db.auto_commit():
                query.update(
                    {
                        "status": "lost",
                        "summary": "执行进程已结束，子任务中断（已有结果仍可回查）",
                        "ended_at": _utcnow_naive(),
                    },
                    synchronize_session=False,
                )
            logger.warning("巡检收敛 %d 条无主任务（lost）", count)
            return count
        except Exception:
            logger.warning("巡检收敛无主子任务失败", exc_info=True)
            return 0

    def list_orphan_task_ids(
        self,
        active_message_ids: set[str] | None = None,
        *,
        grace_seconds: int = 300,
        limit: int = 3,
    ) -> list[str]:
        """与 ``sweep_orphans`` 同一判定条件，返回待收敛任务 id（供自动恢复用）。

        只取最近 ``limit`` 条：自动恢复是「进程重启后兜底」，不应把历史积压
        一次性全部重跑（会产生大量重复副作用与算力消耗）。
        """
        from datetime import timedelta

        from internal.model import TaskSession

        active = {str(item) for item in (active_message_ids or set())}
        try:
            query = self.db.session.query(TaskSession.id).filter(
                TaskSession.status.in_(("pending", "running")),
                TaskSession.created_at
                < _utcnow_naive() - timedelta(seconds=max(0, int(grace_seconds))),
            )
            if active:
                query = query.filter(
                    ~TaskSession.parent_message_id.in_(
                        [UUID(message_id) for message_id in active]
                    )
                )
            rows = (
                query.order_by(TaskSession.created_at.desc())
                .limit(max(1, int(limit)))
                .all()
            )
            return [str(row[0]) for row in rows]
        except Exception:
            logger.warning("查询无主子任务失败", exc_info=True)
            return []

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

        mapping = {
            "running": STATE_RUNNING,
            "completed": STATE_DONE,
            "failed": STATE_FAILED,
            "cancelled": STATE_CANCELLED,
            # lost = 执行进程已不在、结果可能不完整：工作项按失败收敛。
            "lost": STATE_FAILED,
        }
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
                describe_task_session_transition(status),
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
                # 所属主消息：任务坞的父子关系与挂起/终止都必须用它，
                # 不能用 task_id（t1/t2），否则取消会打到不存在的 scope（2026-11-15 实测）。
                "parent_message_id": str(row.parent_message_id),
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
