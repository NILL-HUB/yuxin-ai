"""阶段 0：工作流发布调试门禁（坏图不能上线）。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ValidateErrorException
from internal.service.workflow_service import WorkflowService


def _service(workflow):
    service = WorkflowService.__new__(WorkflowService)
    service.get_workflow = lambda *_args, **_kwargs: workflow
    return service


def test_publish_requires_debug_passed():
    workflow = SimpleNamespace(
        id=uuid4(), is_debug_passed=False, draft_graph={"nodes": [], "edges": []}
    )
    service = _service(workflow)

    with pytest.raises(ValidateErrorException) as exc:
        service.publish_workflow(uuid4(), SimpleNamespace(id=uuid4()))

    assert "调试" in str(exc.value)
