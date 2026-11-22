"""参考视频拆解工作流模板单测。"""

from uuid import uuid4

from internal.core.workflow.templates.reference_study import (
    build_reference_study_workflow,
    workflow_graph,
)
from internal.core.workflow.workflow import WorkflowToolAdapter


def _build():
    return build_reference_study_workflow(account_id=uuid4())


def test_reference_study_config_is_valid():
    config = _build()
    assert config.name == "reference_study"
    assert len(config.nodes) == 3
    assert len(config.edges) == 2
    assert [n.node_type for n in config.nodes] == ["start", "tool", "end"]


def test_reference_study_args_schema():
    schema = WorkflowToolAdapter._build_args_schema(_build())
    fields = schema.model_fields
    assert fields["reference_video"].is_required()
    assert not fields["lang"].is_required()


def test_reference_study_binds_host_os_tool():
    config = _build()
    tool_node = next(n for n in config.nodes if n.node_type == "tool")
    assert (tool_node.provider_id, tool_node.tool_id) == ("host_os", "video_deconstruct")


def test_reference_study_graph_keeps_subclass_fields():
    graph = workflow_graph(_build())
    tool_node = next(n for n in graph["nodes"] if n["node_type"] == "tool")
    # 多态 dump 必须保留 provider_id/tool_id（直接 model_dump 会丢）
    assert tool_node["provider_id"] == "host_os"
    assert tool_node["tool_id"] == "video_deconstruct"
