"""子流程循环/深度护栏。"""

from uuid import uuid4

import pytest

from internal.core.workflow.entities.node_entity import NodeType
from internal.core.workflow.nodes.sub_workflow.sub_workflow_entity import (
    SubWorkflowNodeData,
)
from internal.core.workflow.nodes.sub_workflow.sub_workflow_node import (
    MAX_SUB_WORKFLOW_DEPTH,
    _SUB_WORKFLOW_STACK,
    SubWorkflowNode,
)
from internal.exception import FailException


def _node(workflow_id):
    return SubWorkflowNode(
        node_data=SubWorkflowNodeData(
            id=uuid4(),
            node_type=NodeType.SUB_WORKFLOW,
            workflow_id=workflow_id,
        )
    )


def test_cycle_is_rejected(monkeypatch):
    workflow_id = uuid4()
    node = _node(workflow_id)
    monkeypatch.setattr(
        SubWorkflowNode,
        "_execute_sub_workflow_inner",
        lambda self, inputs, config: {"ok": True},
    )
    token = _SUB_WORKFLOW_STACK.set((str(workflow_id),))
    try:
        with pytest.raises(FailException):
            node._execute_sub_workflow({}, None)
    finally:
        _SUB_WORKFLOW_STACK.reset(token)


def test_depth_limit_is_rejected(monkeypatch):
    node = _node(uuid4())
    monkeypatch.setattr(
        SubWorkflowNode,
        "_execute_sub_workflow_inner",
        lambda self, inputs, config: {"ok": True},
    )
    token = _SUB_WORKFLOW_STACK.set(
        tuple(str(uuid4()) for _ in range(MAX_SUB_WORKFLOW_DEPTH))
    )
    try:
        with pytest.raises(FailException):
            node._execute_sub_workflow({}, None)
    finally:
        _SUB_WORKFLOW_STACK.reset(token)


def test_normal_call_records_and_resets_stack(monkeypatch):
    workflow_id = uuid4()
    node = _node(workflow_id)
    monkeypatch.setattr(
        SubWorkflowNode,
        "_execute_sub_workflow_inner",
        lambda self, inputs, config: {"ok": True},
    )

    result = node._execute_sub_workflow({}, None)

    assert result == {"ok": True}
    assert _SUB_WORKFLOW_STACK.get() == ()
