import logging
import math
from uuid import UUID

from internal.exception import FailException, NotFoundException
from internal.extension.database_extension import db
from internal.entity.workflow_entity import WorkflowStatus
from internal.lib.helper import datetime_to_timestamp, escape_like_pattern
from internal.model.admin import AdminUser, AuditLog
from internal.model.workflow import Workflow
from internal.lib.asset_url_resolver import refresh_asset_url

logger = logging.getLogger(__name__)


class AdminWorkflowService:
    def __init__(self, session=None):
        self.session = session or db.session

    def list_workflows(self, *, search: str = "", status: str = "all", current_page: int = 1, page_size: int = 20) -> dict[str, object]:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = self.session.query(Workflow)
        if search:
            query = query.filter(Workflow.name.ilike(f"%{escape_like_pattern(search)}%"))
        if status and status != "all":
            query = query.filter(Workflow.status == status)
        total = query.count()
        workflows = query.order_by(Workflow.created_at.desc()).offset((current_page - 1) * page_size).limit(page_size).all()
        return {
            "list": [self._serialize_workflow(workflow) for workflow in workflows],
            "paginator": {
                "total_record": total,
                "total_page": math.ceil(total / page_size) if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def get_workflow(self, workflow_id: UUID) -> dict[str, object]:
        workflow = self.session.query(Workflow).filter(Workflow.id == workflow_id).one_or_none()
        if workflow is None:
            raise NotFoundException("工作流不存在")
        return self._serialize_workflow(workflow)

    def update_workflow(self, workflow_id: UUID, *, status: str | None = None, task_keywords: list[str] | None = None) -> dict[str, object]:
        workflow = self.session.query(Workflow).filter(Workflow.id == workflow_id).one_or_none()
        if workflow is None:
            raise NotFoundException("工作流不存在")
        if status is not None:
            # 系统内置工作流的状态即其可用性锚点：下发 draft/offline 等同于下架，
            # 必须与 offline_workflow / delete / rollback 同受保护。
            if getattr(workflow, "is_system", False) and status != workflow.status:
                raise FailException(f"系统内置工作流禁止变更状态：{workflow.name}")
            workflow.status = status
        if task_keywords is not None:
            workflow.task_keywords = [str(k).strip() for k in task_keywords if isinstance(k, str) and str(k).strip()]
        self.session.commit()
        return self._serialize_workflow(workflow)

    def offline_workflow(self, workflow_id: UUID) -> None:
        workflow = self.session.query(Workflow).filter(Workflow.id == workflow_id).one_or_none()
        if workflow is None:
            raise NotFoundException("工作流不存在")
        if getattr(workflow, "is_system", False):
            raise FailException(f"系统内置工作流禁止下架：{workflow.name}")
        workflow.status = WorkflowStatus.OFFLINE.value
        self.session.commit()

    def batch_offline_workflows(self, workflow_ids: list[UUID]) -> dict[str, object]:
        """批量下架工作流，返回成功/失败统计（系统内置工作流逐条拒绝，不影响其余）"""
        succeeded: list[str] = []
        failed: list[dict[str, str]] = []
        for workflow_id in workflow_ids:
            try:
                workflow = self.session.query(Workflow).filter(Workflow.id == workflow_id).one_or_none()
                if workflow is None:
                    failed.append({"id": str(workflow_id), "reason": "工作流不存在"})
                    continue
                if getattr(workflow, "is_system", False):
                    failed.append({"id": str(workflow_id), "reason": "系统内置工作流，禁止下架"})
                    continue
                workflow.status = WorkflowStatus.OFFLINE.value
                succeeded.append(str(workflow_id))
            except Exception as e:
                logger.warning("批量下架工作流失败: workflow_id=%s, error=%s", workflow_id, e)
                failed.append({"id": str(workflow_id), "reason": str(e)})
        self.session.commit()
        return {"succeeded": succeeded, "failed": failed}

    def set_system_protection(
        self,
        workflow_id: UUID,
        enabled: bool,
        *,
        admin_user_id,
        reason: str,
    ) -> dict[str, object]:
        """解除/恢复系统内置工作流保护（唯一绕行口，必须写审计）。

        与 app 同设计：不做界面按钮，要求「超级管理员 + 必填原因 + 审计」。
        """
        normalized_reason = str(reason or "").strip()
        if not normalized_reason:
            raise FailException("解除/恢复系统保护必须填写原因（将写入审计日志）")
        workflow = self.session.query(Workflow).filter(Workflow.id == workflow_id).one_or_none()
        if workflow is None:
            raise NotFoundException("工作流不存在")
        before = bool(getattr(workflow, "is_system", False))
        after = bool(enabled)
        if before == after:
            return self._serialize_workflow(workflow)

        workflow.is_system = after
        self.session.add(AuditLog(
            admin_user_id=admin_user_id,
            action="workflow.system_protection.disable" if not after else "workflow.system_protection.enable",
            resource_type="workflow",
            resource_id=str(workflow.id),
            before_data={"is_system": before},
            after_data={"is_system": after, "reason": normalized_reason, "workflow_name": workflow.name},
        ))
        self.session.commit()
        logger.info(
            "系统内置工作流保护变更 workflow=%s(%s) %s->%s by=%s reason=%s",
            workflow.id, workflow.name, before, after, admin_user_id, normalized_reason,
        )
        return self._serialize_workflow(workflow)

    def _resolve_creator_name(self, created_by_admin) -> str:
        """根据创建管理员 id 解析展示名（平台级资源归属显示为创建者）"""
        if not created_by_admin:
            return ""
        admin_user = self.session.query(AdminUser.name).filter(AdminUser.id == created_by_admin).one_or_none()
        if admin_user is None:
            return ""
        return admin_user[0] or ""

    def _serialize_workflow(self, workflow: Workflow) -> dict[str, object]:
        return {
            "id": str(workflow.id),
            "name": workflow.name,
            "tool_call_name": workflow.tool_call_name,
            "icon": refresh_asset_url(workflow.icon),
            "description": workflow.description,
            "status": workflow.status,
            "task_keywords": list(getattr(workflow, "task_keywords", None) or []),
            "is_system": bool(getattr(workflow, "is_system", False)),
            "creator_name": self._resolve_creator_name(workflow.created_by_admin),
            "created_at": datetime_to_timestamp(workflow.created_at),
            "updated_at": datetime_to_timestamp(workflow.updated_at),
        }
