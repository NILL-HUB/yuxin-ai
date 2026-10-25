"""系统内置工作流保护（is_system）单测。

对应用户拍板的资产归属规则：平台资产只由管理员维护，锚点工作流不得被顺手
下架/删除/回滚，唯一绕行口是 super_admin + 审计的 system-protection 接口。
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import FailException, NotFoundException
from internal.service.admin_workflow_service import AdminWorkflowService


class _WorkflowQuery:
    def __init__(self, workflow):
        self._workflow = workflow

    def filter(self, *_args):
        return self

    def one_or_none(self):
        return self._workflow


class _ScalarQuery:
    def one_or_none(self):
        return None


class _SessionStub:
    def __init__(self, workflow):
        self._workflow = workflow
        self.added = []
        self.committed = False

    def query(self, model, *_args):
        # AdminUser.name（创建者名解析）走标量查询，其余视为 Workflow 查询
        if isinstance(model, type):
            return _WorkflowQuery(self._workflow)
        return _ScalarQuery()

    def add(self, item):
        self.added.append(item)

    def commit(self):
        self.committed = True


def _workflow(*, is_system: bool):
    return SimpleNamespace(
        id=uuid4(),
        name="锚点工作流",
        tool_call_name="anchor_workflow",
        icon="",
        description="",
        status="published",
        task_keywords=[],
        is_system=is_system,
        created_by_admin=None,
        created_at=None,
        updated_at=None,
    )


class TestAdminWorkflowSystemProtection:
    def test_offline_rejects_system_workflow(self):
        workflow = _workflow(is_system=True)
        service = AdminWorkflowService(session=_SessionStub(workflow))

        with pytest.raises(FailException) as exc_info:
            service.offline_workflow(workflow.id)

        assert "系统内置" in str(exc_info.value)
        assert workflow.status == "published"

    def test_batch_offline_reports_system_workflow_as_failed(self):
        system_workflow = _workflow(is_system=True)

        class _ListQuery(_WorkflowQuery):
            pass

        session = _SessionStub(system_workflow)
        service = AdminWorkflowService(session=session)

        result = service.batch_offline_workflows([system_workflow.id])

        assert result["succeeded"] == []
        assert result["failed"][0]["reason"] == "系统内置工作流，禁止下架"
        assert system_workflow.status == "published"

    def test_update_status_rejects_system_workflow(self):
        workflow = _workflow(is_system=True)
        service = AdminWorkflowService(session=_SessionStub(workflow))

        with pytest.raises(FailException) as exc_info:
            service.update_workflow(workflow.id, status="offline")

        assert "系统内置" in str(exc_info.value)
        assert workflow.status == "published"

    def test_update_status_noop_when_unchanged(self):
        workflow = _workflow(is_system=True)
        service = AdminWorkflowService(session=_SessionStub(workflow))

        result = service.update_workflow(workflow.id, status="published")

        assert result["status"] == "published"

    def test_set_system_protection_toggles_and_writes_audit(self):
        workflow = _workflow(is_system=True)
        session = _SessionStub(workflow)
        service = AdminWorkflowService(session=session)

        result = service.set_system_protection(
            workflow.id, False, admin_user_id=uuid4(), reason="需要临时调整锚点工作流"
        )

        assert result["is_system"] is False
        assert workflow.is_system is False
        assert session.committed is True
        assert len(session.added) == 1
        audit = session.added[0]
        assert audit.action == "workflow.system_protection.disable"
        assert "需要临时调整锚点工作流" in audit.after_data["reason"]

    def test_set_system_protection_requires_reason(self):
        workflow = _workflow(is_system=True)
        service = AdminWorkflowService(session=_SessionStub(workflow))

        with pytest.raises(FailException):
            service.set_system_protection(
                workflow.id, False, admin_user_id=uuid4(), reason="  "
            )

    def test_set_system_protection_missing_workflow(self):
        service = AdminWorkflowService(session=_SessionStub(None))

        with pytest.raises(NotFoundException):
            service.set_system_protection(
                uuid4(), False, admin_user_id=uuid4(), reason="调整"
            )

    def test_serialize_workflow_exposes_is_system(self):
        workflow = _workflow(is_system=True)
        service = AdminWorkflowService(session=_SessionStub(workflow))

        result = service.get_workflow(workflow.id)

        assert result["is_system"] is True


class TestWorkflowServiceAdminSystemProtection:
    def _build_service(self, workflow):
        from internal.service.workflow_service import WorkflowService

        service = WorkflowService(
            db=SimpleNamespace(session=None),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=SimpleNamespace(),
        )
        service.get = lambda _model, _pk: workflow
        return service

    def test_delete_for_admin_rejects_system_workflow(self):
        workflow = _workflow(is_system=True)
        service = self._build_service(workflow)

        with pytest.raises(FailException) as exc_info:
            service.delete_workflow_for_admin(workflow.id)

        assert "系统内置" in str(exc_info.value)

    def test_rollback_for_admin_rejects_system_workflow(self):
        workflow = _workflow(is_system=True)
        service = self._build_service(workflow)

        with pytest.raises(FailException) as exc_info:
            service.rollback_workflow_version_for_admin(workflow.id, uuid4())

        assert "系统内置" in str(exc_info.value)
