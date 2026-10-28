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


def _var(name, type_name, required=True, validation=None):
    return SimpleNamespace(
        name=name, type=type_name, required=required, meta={"validation": validation or {}}
    )


def _node(*variables):
    return SimpleNamespace(outputs=list(variables))


def test_required_string_cannot_be_empty():
    with pytest.raises(FailException) as exc:
        WorkflowToolAdapter._validate_outputs({"answer": "   "}, _node(_var("answer", "string")))
    assert "语义校验失败" in str(exc.value)


def test_allow_empty_string_is_accepted():
    WorkflowToolAdapter._validate_outputs(
        {"answer": ""}, _node(_var("answer", "string", validation={"allow_empty": True}))
    )


def test_number_range_rules():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"score": 0}, _node(_var("score", "float", validation={"min": 1, "max": 5}))
        )
    WorkflowToolAdapter._validate_outputs(
        {"score": 3}, _node(_var("score", "float", validation={"min": 1, "max": 5}))
    )


def test_enum_rule():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"status": "unknown"},
            _node(_var("status", "string", validation={"enum": ["ok", "failed"]})),
        )


def test_pattern_and_format_rules():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"code": "abc"},
            _node(_var("code", "string", validation={"pattern": r"^\d+$"})),
        )
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_outputs(
            {"email": "not-an-email"},
            _node(_var("email", "string", validation={"format": "email"})),
        )
    WorkflowToolAdapter._validate_outputs(
        {"email": "a@b.com"},
        _node(_var("email", "string", validation={"format": "email"})),
    )


def test_input_validation_uses_same_rules():
    with pytest.raises(FailException):
        WorkflowToolAdapter._validate_values(
            {"count": 0}, [_var("count", "int", validation={"min": 1})], "输入"
        )


def test_error_code_classification():
    assert (
        WorkflowToolAdapter._error_code_for_exception(
            FailException("工作流输出语义校验失败：字段 x 不能为空")
        )
        == "output_semantic_failed"
    )
    assert (
        WorkflowToolAdapter._error_code_for_exception(
            FailException("工作流输入语义校验失败：字段 x 不能为空")
        )
        == "input_semantic_failed"
    )
