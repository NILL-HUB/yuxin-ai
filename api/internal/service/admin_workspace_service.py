"""管理员 Agent 工作台 BFF（聚合与分派，不复制业务实现）。

职责边界：
- **聚合**：总览 / 待处理 / 运行记录，把散落在各板块的待办收敛成统一视角；
- **分派**：审批动作按类型交回原服务（草稿、提案、工作流版本、失败 run）；
- **不复制**：不重新实现权限、草稿状态机、提案审批或工作流发布。

为什么需要 BFF：管理端 Agent 能力散落在 5 个侧边栏分组，前端若逐页拼数据，
会出现「总览数不准、待办各页一套、运行无统一台账」的长期漂移。工作台只认
本服务的输出，后续新增待办类型时只改这一处。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from injector import inject

from internal.entity.admin_agent_entity import AutomationLevel
from internal.exception import NotFoundException
from internal.lib.helper import datetime_to_timestamp
from internal.model import (
    AdminAgent,
    AgentCreationProposal,
    ScheduleTask,
    ToolAcquisitionProposal,
    Workflow,
    WorkflowVersion,
)
from internal.service.admin_agent_run_service import AdminAgentRunService
from internal.service.admin_change_draft_service import AdminChangeDraftService
from internal.service.admin_work_item_service import (
    ITEM_STATUS_APPROVED,
    ITEM_STATUS_PENDING,
    ITEM_STATUS_REJECTED,
    AdminWorkItemService,
)
from pkg.sqlalchemy import SQLAlchemy


# item_type → 决议所需权限（与既有页面路由保持同源）
RESOLVE_PERMISSION_BY_TYPE = {
    "agent_draft": "agent_pool:manage",
    "failed_run": "agent_pool:manage",
    "agent_proposal": "app:update",
    "tool_proposal": "tool_governance:manage",
    "workflow_version": "workflow:update",
}

# 运行时状态的中文标签由前端 i18n 负责；后端只给稳定枚举。
_ITEM_TYPE_ALIASES = {
    "agent_draft": "agent_draft",
    "failed_run": "failed_run",
    "agent_proposal": "agent_proposal",
    "tool_proposal": "tool_proposal",
    "workflow_version": "workflow_version",
}


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class AdminWorkspaceService:
    db: SQLAlchemy
    run_service: AdminAgentRunService
    work_item_service: AdminWorkItemService
    draft_service: AdminChangeDraftService

    # ------------------------------------------------------------------
    # 总览
    # ------------------------------------------------------------------

    def overview(self, *, admin_user_id: UUID, admin_permissions: list[str]) -> dict[str, Any]:
        agents = self._my_agents(admin_user_id)
        agent_ids = [agent.id for agent in agents]
        since_24h = _utcnow_naive() - timedelta(hours=24)

        active_agent_ids: set[str] = set()
        if agent_ids:
            # 只查「最近 24h 有 run」的 agent，避免把全量 run 拉进内存。
            from internal.model.admin_workspace import AdminAgentRun

            active_agent_ids = {
                str(row[0])
                for row in (
                    self.db.session.query(AdminAgentRun.agent_id)
                    .filter(
                        AdminAgentRun.admin_user_id == admin_user_id,
                        AdminAgentRun.started_at >= since_24h,
                        AdminAgentRun.agent_id.isnot(None),
                    )
                    .distinct()
                    .all()
                )
                if row[0] is not None
            }

        inbox = self.inbox(
            admin_user_id=admin_user_id,
            admin_permissions=admin_permissions,
            status=ITEM_STATUS_PENDING,
            limit=200,
        )
        by_type: dict[str, int] = {}
        for item in inbox:
            key = str(item.get("type") or "")
            by_type[key] = by_type.get(key, 0) + 1

        schedule_query = self.db.session.query(ScheduleTask).filter(
            ScheduleTask.owner_type == "admin"
        )
        if agent_ids:
            schedule_query = schedule_query.filter(
                ScheduleTask.admin_agent_id.in_(agent_ids)
            )
        else:
            schedule_query = schedule_query.filter(False)
        schedules = schedule_query.all()
        now = _utcnow_naive()
        upcoming = [
            item for item in schedules
            if item.enabled and item.next_run_at is not None and item.next_run_at >= now
        ]
        consecutive_failed = [
            item for item in schedules
            if str(item.last_run_status or "") == "failed" and bool(item.enabled)
        ]

        agent_names = self._agent_name_map(admin_user_id)
        return {
            "agents": {
                "total": len(agents),
                "enabled": sum(1 for agent in agents if bool(agent.enabled)),
                "active_24h": len(active_agent_ids),
            },
            "inbox": {
                "pending": sum(by_type.values()),
                "by_type": by_type,
            },
            "runs": self.run_service.stats(admin_user_id=admin_user_id, since_hours=24),
            "recent_runs": [
                self._dump_run(
                    row,
                    agent_name=agent_names.get(str(row.agent_id), ""),
                )
                for row in self.run_service.list_runs(
                    admin_user_id=admin_user_id, limit=8
                )
            ],
            "schedules": {
                "total": len(schedules),
                "enabled": sum(1 for item in schedules if bool(item.enabled)),
                "upcoming": len(upcoming),
                "failed_last_run": len(consecutive_failed),
            },
        }

    # ------------------------------------------------------------------
    # 待处理
    # ------------------------------------------------------------------

    def inbox(
        self,
        *,
        admin_user_id: UUID,
        admin_permissions: list[str],
        item_type: str = "",
        status: str = ITEM_STATUS_PENDING,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """统一待办列表。

        组成：
        1. 持久化 `admin_work_item`（草稿、失败 run 等由事件投影的条目）；
        2. 全局提案/工作流版本（平台级审批，不按管理员复制数据，实时读取）。
        """
        self._sync_pending(admin_user_id=admin_user_id)
        items = [
            self._dump_work_item(item)
            for item in self.work_item_service.list_items(
                admin_user_id=admin_user_id,
                status=status,
                item_type=item_type,
                limit=limit,
                offset=offset,
            )
        ]
        if status == ITEM_STATUS_PENDING:
            items.extend(self._live_items(admin_permissions=admin_permissions))
        if item_type:
            items = [item for item in items if str(item.get("type")) == item_type]
        items.sort(key=lambda item: int(item.get("created_at") or 0), reverse=True)
        return items[: max(min(int(limit or 100), 200), 1)]

    def counts(self, *, admin_user_id: UUID, admin_permissions: list[str]) -> dict[str, int]:
        self._sync_pending(admin_user_id=admin_user_id)
        result = self.work_item_service.counts(
            admin_user_id=admin_user_id, status=ITEM_STATUS_PENDING
        )
        for item in self._live_items(admin_permissions=admin_permissions):
            key = str(item.get("type") or "")
            result[key] = result.get(key, 0) + 1
        return result

    # ------------------------------------------------------------------
    # 运行记录
    # ------------------------------------------------------------------

    def runs(
        self,
        *,
        admin_user_id: UUID,
        agent_id: UUID | None = None,
        trigger: str = "",
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        rows = self.run_service.list_runs(
            admin_user_id=admin_user_id,
            agent_id=agent_id,
            trigger=trigger,
            status=status,
            limit=limit,
            offset=offset,
        )
        agent_names = self._agent_name_map(admin_user_id)
        return [
            self._dump_run(row, agent_name=agent_names.get(str(row.agent_id), ""))
            for row in rows
        ]

    # ------------------------------------------------------------------
    # 决议分派
    # ------------------------------------------------------------------

    def resolve(
        self,
        *,
        admin_user_id: UUID,
        admin_permissions: list[str],
        item_type: str,
        item_id: str,
        action: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """把一个待办决议分派回原服务，并同步本台账状态。

        `action`：approve / reject。失败 run 额外支持 dismiss。
        """
        normalized_type = _ITEM_TYPE_ALIASES.get(str(item_type))
        if normalized_type is None:
            raise ValueError(f"不支持的待办类型：{item_type}")
        required = RESOLVE_PERMISSION_BY_TYPE.get(normalized_type, "")
        if required and required not in set(admin_permissions):
            raise PermissionError(f"缺少 {required} 权限，无法处理该待办")

        self._audit(
            admin_user_id=admin_user_id,
            action=f"admin_workspace.{normalized_type}.{action}",
            resource_type=normalized_type,
            resource_id=str(item_id),
            after_data={"reason": reason},
        )

        work_item = None
        try:
            work_item = self.work_item_service.get(
                UUID(str(item_id)), admin_user_id=admin_user_id
            )
        except (ValueError, TypeError, AttributeError):
            work_item = None

        if normalized_type == "agent_draft":
            draft = self._find_draft_for_admin(
                admin_user_id=admin_user_id, item_id=item_id, work_item=work_item
            )
            if action == "approve":
                agent_id = _draft_agent_id(draft)
                if agent_id is None:
                    raise ValueError("草稿缺少 Agent 归属，无法执行")
                applied, result = self.apply_draft(
                    admin_user_id=admin_user_id,
                    admin_permissions=admin_permissions,
                    agent_id=agent_id,
                    draft_id=draft.id,
                )
                self._resolve_work_item(work_item, action="approve", admin_user_id=admin_user_id)
                return {"type": normalized_type, "status": "applied", "draft": applied, "result": result}
            if action == "reject":
                if str(draft.status) == "pending":
                    rejected = self.draft_service.reject_draft(
                        draft_id=draft.id,
                        rejected_by=admin_user_id,
                        reason=reason,
                    )
                    self._resolve_work_item(work_item, action="reject", admin_user_id=admin_user_id)
                    return {
                        "type": normalized_type,
                        "status": "rejected",
                        "draft": self._dump_draft(rejected),
                    }
                rolled = self.draft_service.rollback_draft(
                    draft_id=draft.id, rolled_back_by=admin_user_id, reason=reason
                )
                self._resolve_work_item(work_item, action="reject", admin_user_id=admin_user_id)
                return {"type": normalized_type, "status": "rolled_back", "draft": self._dump_draft(rolled)}
            raise ValueError(f"草稿不支持动作：{action}")

        if normalized_type == "failed_run":
            if work_item is None:
                raise NotFoundException("待办不存在")
            if action not in {"approve", "reject", "dismiss"}:
                raise ValueError(f"失败运行不支持动作：{action}")
            self._resolve_work_item(work_item, action=action, admin_user_id=admin_user_id)
            return {"type": normalized_type, "status": action}

        if normalized_type == "agent_proposal":
            if action not in {"approve", "reject"}:
                raise ValueError(f"Agent 提案不支持动作：{action}")
            from internal.service.agent_creation_proposal_service import (
                AgentCreationProposalService,
            )

            service = self._resolve_service(AgentCreationProposalService)
            proposal_id = UUID(str(item_id))
            if action == "approve":
                result = service.approve(
                    proposal_id, admin_user_id=admin_user_id, comment=reason
                )
            else:
                result = service.reject(
                    proposal_id, admin_user_id=admin_user_id, comment=reason
                )
            return {"type": normalized_type, "status": action, "result": result}

        if normalized_type == "tool_proposal":
            if action not in {"approve", "reject"}:
                raise ValueError(f"工具提案不支持动作：{action}")
            from internal.service.tool_acquisition_service import (
                ToolAcquisitionService,
            )

            service = self._resolve_service(ToolAcquisitionService)
            proposal_id = UUID(str(item_id))
            if action == "approve":
                result = service.approve(proposal_id, admin_user_id=admin_user_id)
            else:
                result = service.reject(
                    proposal_id, admin_user_id=admin_user_id, reason=reason
                )
            return {"type": normalized_type, "status": action, "result": result}

        if normalized_type == "workflow_version":
            if action not in {"approve", "reject"}:
                raise ValueError(f"工作流版本不支持动作：{action}")
            from internal.service.workflow_service import WorkflowService

            payload = dict(getattr(work_item, "payload", None) or {}) if work_item else {}
            workflow_id = payload.get("workflow_id")
            if not workflow_id:
                # 实时条目没有持久化 work_item；按 version_id 回查所属工作流，
                # 避免前端必须重复传 payload（统一待办只认 type+id）。
                version = (
                    self.db.session.query(WorkflowVersion)
                    .filter(WorkflowVersion.id == UUID(str(item_id)))
                    .one_or_none()
                )
                if version is not None:
                    workflow_id = str(version.workflow_id)
            if not workflow_id:
                raise ValueError("工作流版本待办缺少 workflow_id")
            service = self._resolve_service(WorkflowService)
            if action == "approve":
                service.approve_workflow_version(
                    UUID(str(workflow_id)),
                    UUID(str(item_id)),
                    admin_user_id=admin_user_id,
                    comment=reason,
                )
            else:
                service.reject_workflow_version(
                    UUID(str(workflow_id)),
                    UUID(str(item_id)),
                    admin_user_id=admin_user_id,
                    comment=reason,
                )
            return {"type": normalized_type, "status": action}

        raise ValueError(f"不支持的待办类型：{item_type}")

    # ------------------------------------------------------------------
    # 草稿执行（供 BFF 与既有草稿路由共用，避免第二套实现）
    # ------------------------------------------------------------------

    def apply_draft(
        self,
        *,
        admin_user_id: UUID,
        admin_permissions: list[str],
        agent_id: UUID,
        draft_id: UUID,
    ) -> tuple[dict[str, Any], Any]:
        """应用草稿：先生成执行身份，再真实执行板块动作，最后落台账。

        与旧路由的关键差异：**执行必须经过 `AdminAgentExecutionService`**，
        因此同样写审计、走权限交集；人工点击「应用」视为人工授权，本次按
        autonomous 执行，不再二次转草稿。
        """
        from internal.service.admin_agent_board_tools import BoardToolExecutor
        from internal.service.admin_agent_execution_service import (
            AdminAgentExecutionService,
        )
        from internal.service.admin_agent_service import AdminAgentService
        from internal.service.audit_log_service import AuditLogService

        agent_service = self._resolve_service(AdminAgentService)
        agent = agent_service.get_agent(
            agent_id=agent_id, admin_user_id=admin_user_id
        )
        if agent is None:
            raise NotFoundException("Agent 不存在")
        draft = self.draft_service.get_draft(draft_id)
        if _draft_agent_id(draft) not in (None, agent_id):
            raise PermissionError("该草稿不属于此 Agent")
        if str(draft.status) != "pending":
            raise ValueError(f"仅 pending 状态可应用，当前为 {draft.status}")
        board = str((draft.impact or {}).get("board") or draft.policy_type or "")
        action = str((draft.impact or {}).get("action") or "")
        if not board or not action:
            raise ValueError("草稿缺少 board/action 信息，无法执行")
        payload = dict(draft.after_config or {})

        principal = agent_service.get_principal(
            agent_id=agent_id,
            admin_user_id=admin_user_id,
            admin_permissions=admin_permissions,
        )
        if principal is None:
            raise PermissionError("Agent 不可用")
        principal = replace(
            principal,
            automation_policy={board: AutomationLevel.AUTONOMOUS},
        )
        execution = AdminAgentExecutionService(
            board_executor=BoardToolExecutor(),
            draft_service=self.draft_service,
            audit_log_service=AuditLogService(),
        )
        outcome = execution.run(
            principal, board=board, action=action, payload=payload
        )
        if outcome.get("outcome") != "executed":
            raise ValueError("草稿执行未完成，未标记 applied")
        applied = self.draft_service.apply_draft(
            draft_id=draft.id, applied_by=admin_user_id
        )
        return self._dump_draft(applied), outcome.get("result")

    # ------------------------------------------------------------------
    # 内部：待办投影
    # ------------------------------------------------------------------

    def _sync_pending(self, *, admin_user_id: UUID) -> None:
        agent_ids = {str(agent.id) for agent in self._my_agents(admin_user_id)}

        # 1) 待审批草稿 → agent_draft 待办
        for draft in self.draft_service.list_drafts(status=ITEM_STATUS_PENDING):
            draft_agent = _draft_agent_id(draft)
            owner = getattr(draft, "admin_user_id", None)
            if owner is not None and str(owner) != str(admin_user_id):
                continue
            if owner is None and (draft_agent is None or str(draft_agent) not in agent_ids):
                continue
            board = str((draft.impact or {}).get("board") or draft.policy_type or "")
            action = str((draft.impact or {}).get("action") or "")
            self.work_item_service.upsert(
                admin_user_id=admin_user_id,
                item_type="agent_draft",
                source_type="policy_change_draft",
                source_id=str(draft.id),
                title=f"{board}.{action} 变更待审批" if board and action else "变更待审批",
                summary=str((draft.impact or {}).get("description") or "")[:2000],
                risk=str(getattr(draft, "risk", None) or "medium"),
                agent_id=draft_agent,
                payload={
                    "board": board,
                    "action": action,
                    "target_id": str(draft.target_id or ""),
                    "policy_type": str(draft.policy_type or ""),
                    "draft_id": str(draft.id),
                },
            )

        # 草稿在别处（旧草稿页）被应用/回滚后，同步本台账，避免残留 pending。
        for item in self.work_item_service.list_items(
            admin_user_id=admin_user_id,
            status=ITEM_STATUS_PENDING,
            item_type="agent_draft",
        ):
            try:
                draft = self.draft_service.get_draft(UUID(str(item.source_id)))
            except (NotFoundException, ValueError, TypeError):
                self.work_item_service.sync_source_resolution(
                    source_type="policy_change_draft",
                    source_id=str(item.source_id),
                    item_type="agent_draft",
                    resolution="dismissed",
                )
                continue
            if str(draft.status) == "applied":
                self.work_item_service.sync_source_resolution(
                    source_type="policy_change_draft",
                    source_id=str(item.source_id),
                    item_type="agent_draft",
                    resolution=ITEM_STATUS_APPROVED,
                )
            elif str(draft.status) == "rolled_back":
                self.work_item_service.sync_source_resolution(
                    source_type="policy_change_draft",
                    source_id=str(item.source_id),
                    item_type="agent_draft",
                    resolution=ITEM_STATUS_REJECTED,
                )

        # 2) 失败 run → failed_run 待办（已决议的不会被重开）
        agent_names = self._agent_name_map(admin_user_id)
        for run in self.run_service.recent_failures(admin_user_id=admin_user_id, limit=50):
            name = agent_names.get(str(run.agent_id), "管理端 Agent")
            self.work_item_service.upsert(
                admin_user_id=admin_user_id,
                item_type="failed_run",
                source_type="admin_agent_run",
                source_id=str(run.id),
                title=f"{name} 执行失败",
                summary=str(run.error_message or run.error_code or "运行失败")[:2000],
                risk="high",
                agent_id=run.agent_id,
                payload={
                    "run_id": str(run.id),
                    "trigger": str(run.trigger or ""),
                    "error_code": str(run.error_code or ""),
                    "conversation_id": str(run.conversation_id or ""),
                    "schedule_run_id": str(run.schedule_run_id or ""),
                },
            )

    def _live_items(self, *, admin_permissions: list[str]) -> list[dict[str, Any]]:
        """平台级审批的实时投影（不按管理员复制行）。"""
        permissions = set(admin_permissions or [])
        items: list[dict[str, Any]] = []

        if "app:read" in permissions:
            rows = (
                self.db.session.query(AgentCreationProposal)
                .filter(AgentCreationProposal.status == "pending")
                .order_by(AgentCreationProposal.created_at.desc())
                .limit(50)
                .all()
            )
            for row in rows:
                draft = dict(row.draft_config or {})
                items.append({
                    "id": str(row.id),
                    "type": "agent_proposal",
                    "title": f"Agent 提案：{draft.get('name') or '未命名 Agent'}",
                    "summary": str(row.requirement or "")[:2000],
                    "risk": "medium",
                    "status": "pending",
                    "agent_id": None,
                    "created_at": datetime_to_timestamp(row.created_at),
                    "source_type": "agent_creation_proposal",
                    "source_id": str(row.id),
                    "is_live": True,
                    "payload": {"proposal_id": str(row.id)},
                })

        if "tool_governance:read" in permissions:
            rows = (
                self.db.session.query(ToolAcquisitionProposal)
                .filter(ToolAcquisitionProposal.status == "pending")
                .order_by(ToolAcquisitionProposal.created_at.desc())
                .limit(50)
                .all()
            )
            for row in rows:
                items.append({
                    "id": str(row.id),
                    "type": "tool_proposal",
                    "title": f"工具提案：{str(row.gap_key or '')[:120]}",
                    "summary": str(row.gap_descriptor or "")[:2000],
                    "risk": str(row.risk_level or "medium"),
                    "status": "pending",
                    "agent_id": None,
                    "created_at": datetime_to_timestamp(row.created_at),
                    "source_type": "tool_acquisition_proposal",
                    "source_id": str(row.id),
                    "is_live": True,
                    "payload": {"proposal_id": str(row.id)},
                })

        if "workflow:read" in permissions:
            rows = (
                self.db.session.query(WorkflowVersion)
                .filter(WorkflowVersion.review_status == "pending")
                .order_by(WorkflowVersion.created_at.desc())
                .limit(50)
                .all()
            )
            workflow_ids = [row.workflow_id for row in rows]
            names = {
                str(workflow.id): str(workflow.name or "")
                for workflow in (
                    self.db.session.query(Workflow)
                    .filter(Workflow.id.in_(workflow_ids))
                    .all()
                    if workflow_ids
                    else []
                )
            }
            for row in rows:
                workflow_id = str(row.workflow_id)
                items.append({
                    "id": str(row.id),
                    "type": "workflow_version",
                    "title": f"工作流版本待审批：{names.get(workflow_id) or workflow_id[:8]} v{row.version}",
                    "summary": str(row.summary or "")[:2000],
                    "risk": "medium",
                    "status": "pending",
                    "agent_id": None,
                    "created_at": datetime_to_timestamp(row.created_at),
                    "source_type": "workflow_version",
                    "source_id": str(row.id),
                    "is_live": True,
                    "payload": {"workflow_id": workflow_id, "version_id": str(row.id)},
                })

        return items

    def _resolve_work_item(
        self, item, *, action: str, admin_user_id: UUID
    ) -> None:
        if item is None:
            return
        mapped = "reject" if action in {"reject", "dismiss"} else "approve"
        self.work_item_service.resolve(
            item, action=mapped, resolved_by=admin_user_id
        )

    def _find_draft_for_admin(
        self, *, admin_user_id: UUID, item_id: str, work_item
    ):
        from internal.exception import NotFoundException as _NotFound

        draft_id = None
        if work_item is not None and str(work_item.source_type) == "policy_change_draft":
            draft_id = str(work_item.source_id)
        if draft_id is None:
            # 允许前端直接传 draft_id（旧草稿页跳转）
            draft_id = str(item_id)
        try:
            draft = self.draft_service.get_draft(UUID(draft_id))
        except (ValueError, TypeError) as exc:
            raise _NotFound("变更草稿不存在") from exc
        owner = getattr(draft, "admin_user_id", None)
        agent_id = _draft_agent_id(draft)
        my_agent_ids = {str(agent.id) for agent in self._my_agents(admin_user_id)}
        if owner is not None and str(owner) != str(admin_user_id):
            raise PermissionError("该草稿不属于当前管理员")
        if owner is None and (agent_id is None or str(agent_id) not in my_agent_ids):
            raise PermissionError("该草稿不属于当前管理员")
        return draft

    # ------------------------------------------------------------------
    # 内部：查询/序列化
    # ------------------------------------------------------------------

    def _my_agents(self, admin_user_id: UUID) -> list[AdminAgent]:
        return (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.owner_admin_user_id == admin_user_id)
            .order_by(AdminAgent.created_at.asc())
            .all()
        )

    def _agent_name_map(self, admin_user_id: UUID) -> dict[str, str]:
        return {
            str(agent.id): str(agent.name or "")
            for agent in self._my_agents(admin_user_id)
        }

    @staticmethod
    def _resolve_service(service_cls):
        from app.http import asgi_app as a

        return a._get_service(service_cls)

    @staticmethod
    def _audit(**kwargs) -> None:
        """统一决议审计；审计失败不得回滚已完成的业务动作。"""
        import logging

        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService().record(**kwargs)
        except Exception:
            logging.getLogger(__name__).warning(
                "写工作台决议审计失败 action=%s", kwargs.get("action"), exc_info=True
            )

    @staticmethod
    def _dump_run(run, *, agent_name: str = "") -> dict[str, Any]:
        return {
            "id": str(run.id),
            "agent_id": str(run.agent_id or ""),
            "agent_name": agent_name,
            "trigger": str(run.trigger or ""),
            "status": str(run.status or ""),
            "started_at": datetime_to_timestamp(run.started_at),
            "finished_at": datetime_to_timestamp(run.finished_at),
            "duration_ms": int(run.duration_ms or 0),
            "tokens": int(run.tokens or 0),
            "conversation_id": str(run.conversation_id or ""),
            "schedule_run_id": str(run.schedule_run_id or ""),
            "error_code": str(run.error_code or ""),
            "error_message": str(run.error_message or ""),
            "summary": run.summary or {},
        }

    @staticmethod
    def _dump_work_item(item) -> dict[str, Any]:
        return {
            "id": str(item.id),
            "type": str(item.item_type or ""),
            "item_type": str(item.item_type or ""),
            "title": str(item.title or ""),
            "summary": str(item.summary or ""),
            "risk": str(item.risk or "medium"),
            "status": str(item.status or ""),
            "agent_id": str(item.agent_id or ""),
            "created_at": datetime_to_timestamp(item.created_at),
            "resolved_at": datetime_to_timestamp(item.resolved_at),
            "source_type": str(item.source_type or ""),
            "source_id": str(item.source_id or ""),
            "is_live": False,
            "payload": item.payload or {},
        }

    @staticmethod
    def _dump_draft(draft) -> dict[str, Any]:
        return {
            "id": str(draft.id),
            "policy_type": str(draft.policy_type or ""),
            "target_id": str(draft.target_id or ""),
            "before_config": draft.before_config or {},
            "after_config": draft.after_config or {},
            "diff": draft.diff or {},
            "impact": draft.impact or {},
            "status": str(draft.status or ""),
            "agent_id": str(draft.agent_id or ""),
            "admin_user_id": str(draft.admin_user_id or ""),
            "risk": str(draft.risk or "medium"),
            "created_at": datetime_to_timestamp(draft.created_at),
        }


def _draft_agent_id(draft) -> UUID | None:
    value = getattr(draft, "agent_id", None) or (draft.impact or {}).get("agent_id")
    if not value:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None
