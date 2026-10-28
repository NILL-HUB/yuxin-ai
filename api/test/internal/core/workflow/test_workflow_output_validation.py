"""工作流组件输出契约校验。"""

from types import SimpleNamespace

import pytest

from internal.core.workflow.workflow import WorkflowToolAdapter
from internal.exception import FailException


def _end_node(*outputs):
    return SimpleNamespace(
        outputs=[
            SimpleNamespace(name=name, type=type_name, required=required)
            for name, type_name, required in outputs
        ]
    )


def test_missing_output_is_rejected():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs({}, _end_node(("answer", "string", True)))


def test_required_none_is_rejected():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"answer": None}, _end_node(("answer", "string", True))
        )


def test_optional_none_is_allowed():
    WorkflowToolAdapter._validate_outputs(
        {"answer": None}, _end_node(("answer", "string", False))
    )


def test_type_mismatch_is_rejected():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"answer": 1}, _end_node(("answer", "string", True))
        )


def test_int_is_allowed_for_float_output():
    WorkflowToolAdapter._validate_outputs(
        {"score": 1}, _end_node(("score", "float", True))
    )


def test_bool_is_rejected_for_int_output():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"count": True}, _end_node(("count", "int", True))
        )
