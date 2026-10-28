"""工作流组件版本管理员审批。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.workflow_service import WorkflowService


def _service(version):
    service = WorkflowService.__new__(WorkflowService)
    service.db = MagicMock()
    service.db.session.query.return_value.filter.return_value.one_or_none.return_value = version
    service.update = MagicMock()
    service._get_workflow_for_admin = MagicMock(return_value=SimpleNamespace(id="wf-1"))
    return service


def test_approve_switches_current_version_and_graph():
    version = SimpleNamespace(
        id="ver-1", workflow_id="wf-1", review_status="pending", graph={"nodes": []}
    )
    service = _service(version)

    service.approve_workflow_version("wf-1", "ver-1", admin_user_id="admin-1", comment="ok")

    statuses = [call.kwargs.get("status") for call in service.update.call_args_list]
    assert "published" in statuses
    version_call = next(
        call for call in service.update.call_args_list if call.args[0] is version
    )
    assert version_call.kwargs["review_status"] == "approved"
    assert version_call.kwargs["is_current_published"] is True
    assert version_call.kwargs["reviewed_by"] == "admin-1"


def test_reject_keeps_current_graph():
    version = SimpleNamespace(
        id="ver-1", workflow_id="wf-1", review_status="pending", graph={"nodes": []}
    )
    service = _service(version)

    service.reject_workflow_version("wf-1", "ver-1", admin_user_id="admin-1", comment="no")

    assert service.update.call_count == 1
    kwargs = service.update.call_args.kwargs
    assert kwargs["review_status"] == "rejected"
    assert kwargs["review_comment"] == "no"


def test_non_pending_version_is_idempotent():
    version = SimpleNamespace(
        id="ver-1", workflow_id="wf-1", review_status="approved", graph={}
    )
    service = _service(version)

    service.approve_workflow_version("wf-1", "ver-1", admin_user_id="admin-1")

    service.update.assert_not_called()
