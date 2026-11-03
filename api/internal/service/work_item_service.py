"""工作项生命周期服务（单一权威）。

只做三件事：
1. 持久化状态：queued/running/idle/waiting_person/review/blocked/failed/done/cancelled；
2. 记录状态变更日志（work_item_event），解释「为什么现在在这个状态」；
3. 按 resume 描述恢复底层执行器（chat_run / schedule_run）。

不执行任务本身；底层 ChatRunService / ScheduleExecutionService / TaskSessionService
仍是执行明细。状态转移必须走 ``transition``，禁止调用点直接 UPDATE state。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from uuid import UUID

from injector import inject
from redis import Redis
from sqlalchemy import case

from internal.exception import FailException, NotFoundException
from internal.model import WorkItem, WorkItemEvent, WorkMandate
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

KIND_CHAT_RUN = "chat_run"
KIND_SCHEDULE_RUN = "schedule_run"
KIND_TASK_SESSION = "task_session"
KIND_TOOL_CONFIRMATION = "tool_confirmation"
KIND_PROACTIVE_ACTION = "proactive_action"
WORK_ITEM_KINDS = (
    KIND_CHAT_RUN,
    KIND_SCHEDULE_RUN,
    KIND_TASK_SESSION,
    KIND_TOOL_CONFIRMATION,
    KIND_PROACTIVE_ACTION,
)

STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_IDLE = "idle"
STATE_WAITING_PERSON = "waiting_person"
STATE_REVIEW = "review"
STATE_BLOCKED = "blocked"
STATE_FAILED = "failed"
STATE_DONE = "done"
STATE_CANCELLED = "cancelled"
WORK_ITEM_STATES = (
    STATE_QUEUED,
    STATE_RUNNING,
    STATE_IDLE,
    STATE_WAITING_PERSON,
    STATE_REVIEW,
    STATE_BLOCKED,
    STATE_FAILED,
    STATE_DONE,
    STATE_CANCELLED,
)
TERMINAL_STATES = (STATE_DONE, STATE_CANCELLED)
NEEDS_PERSON_STATES = (
    STATE_WAITING_PERSON,
    STATE_REVIEW,
    STATE_BLOCKED,
    STATE_FAILED,
)
RESUMABLE_STATES = (
    STATE_QUEUED,
    STATE_RUNNING,
    STATE_IDLE,
    STATE_WAITING_PERSON,
    STATE_BLOCKED,
    STATE_FAILED,
)

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    STATE_QUEUED: {STATE_RUNNING, STATE_BLOCKED, STATE_FAILED, STATE_CANCELLED},
    STATE_RUNNING: {
        STATE_IDLE,
        STATE_WAITING_PERSON,
        STATE_REVIEW,
        STATE_BLOCKED,
        STATE_FAILED,
        STATE_DONE,
        STATE_CANCELLED,
    },
    STATE_IDLE: {
        STATE_RUNNING,
        STATE_WAITING_PERSON,
        STATE_REVIEW,
        STATE_BLOCKED,
        STATE_FAILED,
        STATE_DONE,
        STATE_CANCELLED,
    },
    STATE_WAITING_PERSON: {STATE_RUNNING, STATE_BLOCKED, STATE_FAILED, STATE_DONE, STATE_CANCELLED},
    STATE_REVIEW: {STATE_RUNNING, STATE_DONE, STATE_CANCELLED},
    STATE_BLOCKED: {STATE_RUNNING, STATE_WAITING_PERSON, STATE_DONE, STATE_FAILED, STATE_CANCELLED},
    STATE_FAILED: {STATE_RUNNING, STATE_WAITING_PERSON, STATE_DONE, STATE_CANCELLED},
    STATE_DONE: set(),
    STATE_CANCELLED: set(),
}


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _as_uuid(value: Any):
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


@inject
@dataclass
class WorkItemService(BaseService):
    db: SQLAlchemy
    redis_client: Redis

    # ------------------------------------------------------------------
    # 创建 / 读取
    # ------------------------------------------------------------------
    def create(
        self,
        *,
        owner_account_id: Any,
        kind: str,
        ref_id: str,
        title: str,
        state: str = STATE_QUEUED,
        summary: str = "",
        conversation_id: Any = None,
        message_id: Any = None,
        parent_work_item_id: Any = None,
        priority: str = "normal",
        assignment: Optional[dict] = None,
        resume: Optional[dict] = None,
        expires_at: Optional[datetime] = None,
        actor_type: str = "system",
        reason: str = "",
    ) -> WorkItem:
        if kind not in WORK_ITEM_KINDS:
            raise FailException(f"不支持的工作项类型: {kind}")
        if state not in WORK_ITEM_STATES:
            raise FailException(f"不支持的工作项状态: {state}")
        existing = self.get_by_ref(kind, ref_id)
        if existing is not None:
            return existing
        with self.db.auto_commit():
            row = WorkItem(
                owner_account_id=owner_account_id,
                kind=kind,
                ref_id=str(ref_id or ""),
                title=(title or "")[:255],
                summary=summary or "",
                state=state,
                state_reason=reason or "",
                conversation_id=conversation_id,
                message_id=message_id,
                parent_work_item_id=parent_work_item_id,
                priority=priority or "normal",
                assignment=assignment or {},
                resume=resume or {},
                expires_at=expires_at,
            )
            self.db.session.add(row)
            self.db.session.flush()
            self.db.session.add(
                WorkItemEvent(
                    work_item_id=row.id,
                    event_type="created",
                    from_state="",
                    to_state=state,
                    reason=reason or "创建工作项",
                    actor_type=actor_type,
                    payload={"kind": kind, "ref_id": str(ref_id or "")},
                )
            )
            work_item_id = row.id
        return self.get(WorkItem, work_item_id)

    def get_for_account(self, work_item_id: Any, account_id: Any) -> WorkItem:
        row = self.get(WorkItem, work_item_id)
        if row is None or str(row.owner_account_id) != str(account_id):
            raise NotFoundException("工作项不存在")
        return row

    def get_by_ref(self, kind: str, ref_id: str) -> Optional[WorkItem]:
        if not ref_id:
            return None
        return (
            self.db.session.query(WorkItem)
            .filter(WorkItem.kind == kind, WorkItem.ref_id == str(ref_id))
            .first()
        )

    def list_for_account(
        self,
        account_id: Any,
        *,
        states: Optional[tuple[str, ...]] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[WorkItem], int]:
        query = self.db.session.query(WorkItem).filter(WorkItem.owner_account_id == account_id)
        if states:
            query = query.filter(WorkItem.state.in_(states))
        total = query.count()
        priority_order = case(
            (WorkItem.priority == "high", 0),
            (WorkItem.priority == "normal", 1),
            else_=2,
        )
        items = (
            query.order_by(priority_order.asc(), WorkItem.updated_at.desc())
            .offset((max(int(page), 1) - 1) * max(int(page_size), 1))
            .limit(min(max(int(page_size), 1), 100))
            .all()
        )
        return items, total

    def list_needs_person(self, account_id: Any, *, page: int = 1, page_size: int = 20):
        return self.list_for_account(
            account_id, states=NEEDS_PERSON_STATES, page=page, page_size=page_size
        )

    def events(self, work_item_id: Any, limit: int = 50) -> list[WorkItemEvent]:
        return (
            self.db.session.query(WorkItemEvent)
            .filter(WorkItemEvent.work_item_id == work_item_id)
            .order_by(WorkItemEvent.created_at.desc())
            .limit(max(1, min(int(limit), 200)))
            .all()
        )

    def get_mandate(self, work_item_id: Any) -> Optional[WorkMandate]:
        return (
            self.db.session.query(WorkMandate)
            .filter(WorkMandate.work_item_id == work_item_id)
            .first()
        )

    # ------------------------------------------------------------------
    # 状态转移
    # ------------------------------------------------------------------
    def transition(
        self,
        work_item_id: Any,
        to_state: str,
        reason: str,
        *,
        report: Optional[dict] = None,
        summary: Optional[str] = None,
        assignment: Optional[dict] = None,
        resume: Optional[dict] = None,
        actor_type: str = "system",
        payload: Optional[dict] = None,
    ) -> WorkItem:
        if to_state not in WORK_ITEM_STATES:
            raise FailException(f"不支持的工作项状态: {to_state}")
        with self.db.auto_commit():
            row = (
                self.db.session.query(WorkItem)
                .filter(WorkItem.id == work_item_id)
                .with_for_update()
                .first()
            )
            if row is None:
                raise NotFoundException("工作项不存在")
            current = str(row.state or "")
            if current == to_state:
                if summary is not None:
                    row.summary = summary
                if report is not None:
                    row.last_report = report
                if assignment is not None:
                    row.assignment = assignment
                if resume is not None:
                    row.resume = resume
                return self.get(WorkItem, work_item_id)
            allowed = _ALLOWED_TRANSITIONS.get(current, set())
            if to_state not in allowed:
                raise FailException(f"非法工作项状态转移: {current} -> {to_state}")
            row.state = to_state
            row.state_reason = (reason or "")[:2000]
            if summary is not None:
                row.summary = summary
            if report is not None:
                row.last_report = report
            if assignment is not None:
                row.assignment = assignment
            if resume is not None:
                row.resume = resume
            if to_state in TERMINAL_STATES:
                row.ended_at = _utcnow_naive()
            self.db.session.add(
                WorkItemEvent(
                    work_item_id=row.id,
                    event_type="transition",
                    from_state=current,
                    to_state=to_state,
                    reason=(reason or "")[:4000],
                    actor_type=actor_type,
                    payload=payload or {},
                )
            )
            updated_id = row.id
        return self.get(WorkItem, updated_id)

    def report(
        self,
        work_item_id: Any,
        kind: str,
        *,
        summary: str = "",
        payload: Optional[dict] = None,
        actor_type: str = "system",
    ) -> WorkItem:
        mapping = {
            "progress": STATE_RUNNING,
            "waiting": STATE_IDLE,
            "ready": STATE_REVIEW,
            "blocked": STATE_BLOCKED,
            "failed": STATE_FAILED,
            "dropped": STATE_DONE,
        }
        to_state = mapping.get(str(kind or ""))
        if to_state is None:
            raise FailException(f"不支持的报告类型: {kind}")
        report = {"kind": kind, "summary": summary or "", "at": _utcnow_naive().isoformat()}
        return self.transition(
            work_item_id,
            to_state,
            f"执行器报告：{kind}",
            report=report,
            summary=summary if summary else None,
            actor_type=actor_type,
            payload={"report": report, **(payload or {})},
        )

    # ------------------------------------------------------------------
    # 恢复 / 取消
    # ------------------------------------------------------------------
    def resume(self, work_item_id: Any, account_id: Any) -> dict:
        row = self.get_for_account(work_item_id, account_id)
        if str(row.state or "") not in RESUMABLE_STATES:
            raise FailException("当前工作项不可恢复")
        if row.mandate_id:
            from internal.service.mandate_service import MandateService

            mandate = self.db.session.query(WorkMandate).get(row.mandate_id)
            check = MandateService(db=self.db).revalidate(mandate)
            if not check.allowed:
                self.transition(
                    row.id,
                    STATE_WAITING_PERSON,
                    check.reason,
                    actor_type="system",
                    payload={"mandate_check": check.reason},
                )
                raise FailException(check.reason)
        resume_spec = dict(row.resume or {})
        kind = str(resume_spec.get("kind") or "")
        if kind == KIND_CHAT_RUN:
            return self._resume_chat_run(row, resume_spec)
        if kind == KIND_SCHEDULE_RUN:
            return self._resume_schedule_run(row, resume_spec)
        raise FailException("该工作项暂不支持从工作项恢复，请到对应入口处理")

    def _resume_chat_run(self, row: WorkItem, spec: dict) -> dict:
        from internal.service.chat_run_service import ChatRunService

        payload = dict(spec.get("payload") or {})
        run_service = ChatRunService(redis_client=self.redis_client)
        run = run_service.create(row.owner_account_id)
        run_id = run["run_id"]
        run_service.set_request(
            run_id,
            query=str(payload.get("query") or ""),
            conversation_id=str(payload.get("conversation_id") or ""),
        )
        from internal.task.assistant_agent_tasks import run_assistant_agent_chat

        run_assistant_agent_chat.delay(
            run_id,
            str(row.owner_account_id),
            {
                "query": str(payload.get("query") or ""),
                "conversation_id": str(payload.get("conversation_id") or ""),
                "image_urls": list(payload.get("image_urls") or []),
                "device_id": payload.get("device_id"),
                "reasoning_effort": str(payload.get("reasoning_effort") or ""),
                "resume": True,
                "work_item_id": str(row.id),
            },
        )
        assignment = dict(row.assignment or {})
        assignment.update({"executor_kind": KIND_CHAT_RUN, "run_id": run_id, "attempts": int(assignment.get("attempts") or 0) + 1})
        self.transition(
            row.id,
            STATE_RUNNING,
            "用户从工作项恢复对话任务",
            assignment=assignment,
            actor_type="user",
            payload={"run_id": run_id},
        )
        return {"kind": KIND_CHAT_RUN, "run_id": run_id, "work_item_id": str(row.id)}

    def _resume_schedule_run(self, row: WorkItem, spec: dict) -> dict:
        from internal.model import ScheduleTask, ScheduleTaskRun
        from internal.task.schedule_tasks import schedule_task_execute

        run = (
            self.db.session.query(ScheduleTaskRun)
            .filter(ScheduleTaskRun.id == _as_uuid(row.ref_id))
            .first()
        )
        if run is None:
            raise FailException("定时任务运行记录不存在")
        task = self.db.session.query(ScheduleTask).get(run.schedule_task_id)
        if task is None:
            raise FailException("定时任务不存在")
        schedule_task_execute.delay(str(task.id))
        assignment = dict(row.assignment or {})
        assignment.update({"executor_kind": KIND_SCHEDULE_RUN, "attempts": int(assignment.get("attempts") or 0) + 1})
        self.transition(
            row.id,
            STATE_DONE,
            "已重新派发定时任务，后续状态见新的运行记录",
            assignment=assignment,
            actor_type="user",
            payload={"schedule_task_id": str(task.id)},
        )
        return {"kind": KIND_SCHEDULE_RUN, "schedule_task_id": str(task.id), "work_item_id": str(row.id)}

    def cancel(self, work_item_id: Any, account_id: Any, reason: str = "") -> dict:
        row = self.get_for_account(work_item_id, account_id)
        if str(row.state or "") in TERMINAL_STATES:
            return {"work_item_id": str(row.id), "state": row.state}
        if str(row.kind or "") == KIND_CHAT_RUN:
            run_id = str((row.assignment or {}).get("run_id") or row.ref_id)
            try:
                from internal.service.chat_run_service import ChatRunService

                ChatRunService(redis_client=self.redis_client).force_finish(
                    run_id, "cancelled", error=reason or "用户取消"
                )
            except Exception:
                logger.warning("取消对话 run 失败 work_item=%s run=%s", row.id, run_id, exc_info=True)
        elif str(row.kind or "") in (KIND_TOOL_CONFIRMATION, KIND_PROACTIVE_ACTION):
            raise FailException("审批类工作项请在审批中心确认或取消")
        elif str(row.kind or "") == KIND_SCHEDULE_RUN:
            raise FailException("定时任务运行无法中途取消，请到定时任务页停用")
        self.transition(
            row.id,
            STATE_CANCELLED,
            reason or "用户取消",
            actor_type="user",
        )
        return {"work_item_id": str(row.id), "state": STATE_CANCELLED}

    # ------------------------------------------------------------------
    # 对账 / 清理
    # ------------------------------------------------------------------
    def reconcile(self, limit: int = 200) -> dict:
        """把底层记录已终态、但工作项仍打开的情况修正过来（只修正，不执行任务）。"""
        from internal.model import ScheduleTaskRun, TaskSession, ToolConfirmation
        from internal.service.chat_run_service import ChatRunService

        fixed = 0
        rows = (
            self.db.session.query(WorkItem)
            .filter(WorkItem.state.notin_(TERMINAL_STATES))
            .order_by(WorkItem.updated_at.asc())
            .limit(max(1, int(limit)))
            .all()
        )
        chat_runs = ChatRunService(redis_client=self.redis_client)
        for row in rows:
            target = None
            reason = ""
            if row.kind == KIND_CHAT_RUN:
                run_id = str((row.assignment or {}).get("run_id") or row.ref_id)
                status = (chat_runs.get(run_id) or {}).get("status")
                target = {"completed": STATE_DONE, "failed": STATE_FAILED, "cancelled": STATE_CANCELLED}.get(status)
                reason = f"对账：chat run 状态 {status}"
            elif row.kind == KIND_SCHEDULE_RUN:
                run = self.db.session.query(ScheduleTaskRun).get(_as_uuid(row.ref_id))
                if run is not None:
                    target = {"success": STATE_DONE, "failed": STATE_FAILED}.get(str(run.status or ""))
                    reason = f"对账：定时运行状态 {run.status}"
            elif row.kind == KIND_TASK_SESSION:
                session = self.db.session.query(TaskSession).get(_as_uuid(row.ref_id))
                if session is not None:
                    target = {"completed": STATE_DONE, "failed": STATE_FAILED}.get(str(session.status or ""))
                    reason = f"对账：任务会话状态 {session.status}"
            elif row.kind in (KIND_TOOL_CONFIRMATION, KIND_PROACTIVE_ACTION):
                confirmation = self.db.session.query(ToolConfirmation).get(_as_uuid(row.ref_id))
                if confirmation is not None:
                    target = {"confirmed": STATE_DONE, "cancelled": STATE_CANCELLED}.get(
                        str(confirmation.status or "")
                    )
                    reason = f"对账：审批状态 {confirmation.status}"
            if target and target != row.state:
                try:
                    self.transition(row.id, target, reason, actor_type="system")
                    fixed += 1
                except Exception:
                    logger.warning("工作项对账转移失败 id=%s target=%s", row.id, target, exc_info=True)
        return {"scanned": len(rows), "fixed": fixed}

    def cleanup(self, retention_days: int = 30, limit: int = 500) -> dict:
        cutoff = _utcnow_naive() - timedelta(days=max(1, int(retention_days)))
        rows = (
            self.db.session.query(WorkItem)
            .filter(WorkItem.state.in_(TERMINAL_STATES), WorkItem.updated_at < cutoff)
            .order_by(WorkItem.updated_at.asc())
            .limit(max(1, int(limit)))
            .all()
        )
        ids = [row.id for row in rows]
        if not ids:
            return {"deleted": 0}
        with self.db.auto_commit():
            self.db.session.query(WorkItemEvent).filter(WorkItemEvent.work_item_id.in_(ids)).delete(
                synchronize_session=False
            )
            self.db.session.query(WorkItem).filter(WorkItem.id.in_(ids)).delete(synchronize_session=False)
        return {"deleted": len(ids)}
