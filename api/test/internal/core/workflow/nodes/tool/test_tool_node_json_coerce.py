"""ToolNode 结构化参数 JSON 还原（纯函数）单测。

背景：工作流变量层只声明标量类型，LLM 节点输出的 plan / document_ids 是 JSON
字符串，而 video_finish(plan: dict)、video_batch_analyze(document_ids: list)
要求结构化参数。这里验证「只按 args_schema 精确还原、不误伤普通字符串」。
"""

import json
from typing import Optional

from pydantic import BaseModel, Field

from internal.core.workflow.nodes.tool.tool_node import coerce_json_inputs


class _FakeArgs(BaseModel):
    plan: dict = Field(..., description="编辑计划")
    document_ids: list[str] = Field(default_factory=list)
    knowledge_base_id: str = ""
    name: Optional[str] = None
    nested: Optional[dict] = None


class _FakeTool:
    args_schema = _FakeArgs


def test_coerces_json_string_for_dict_field():
    plan = {"clips": [{"document_id": "doc-1", "in_sec": 0, "out_sec": 4}]}
    result = coerce_json_inputs(
        _FakeTool(), {"plan": json.dumps(plan, ensure_ascii=False), "knowledge_base_id": "kb"}
    )
    assert result["plan"] == plan
    assert result["knowledge_base_id"] == "kb"


def test_coerces_json_array_for_list_field():
    result = coerce_json_inputs(_FakeTool(), {"document_ids": '["a", "b"]'})
    assert result["document_ids"] == ["a", "b"]


def test_coerces_optional_dict_field():
    result = coerce_json_inputs(_FakeTool(), {"nested": '{"k": 1}'})
    assert result["nested"] == {"k": 1}


def test_keeps_plain_string_field_untouched():
    text = '{"看起来像 JSON 但字段是字符串"}'
    result = coerce_json_inputs(_FakeTool(), {"knowledge_base_id": text})
    assert result["knowledge_base_id"] == text


def test_keeps_invalid_json_value_for_tool_to_report():
    result = coerce_json_inputs(_FakeTool(), {"plan": "{not valid json"})
    assert result["plan"] == "{not valid json"


def test_ignores_non_string_values():
    payload = {"plan": {"already": "dict"}}
    result = coerce_json_inputs(_FakeTool(), payload)
    assert result["plan"] == {"already": "dict"}


def test_without_args_schema_returns_inputs_as_is():
    class _NoSchema:
        pass

    payload = {"plan": '{"a": 1}'}
    assert coerce_json_inputs(_NoSchema(), payload) == payload
