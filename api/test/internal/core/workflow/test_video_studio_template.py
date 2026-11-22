"""视频创作工作流模板单测：配置可构造、节点/边完整、参数 schema 正确、引用语法有效。"""

from uuid import uuid4

from internal.core.workflow.templates.video_studio import build_video_studio_workflow
from internal.core.workflow.workflow import WorkflowToolAdapter


def _build():
    return build_video_studio_workflow(
        account_id=uuid4(),
        model_config={"provider": "test", "model": "test-model"},
    )


def test_video_studio_config_is_valid():
    config = _build()
    assert config.name == "video_studio"
    assert len(config.nodes) == 8
    assert len(config.edges) == 7
    types = [node.node_type for node in config.nodes]
    assert types == ["start", "tool", "code", "tool", "llm", "code", "tool", "end"]


def test_video_studio_tool_args_schema():
    config = _build()
    schema = WorkflowToolAdapter._build_args_schema(config)
    fields = schema.model_fields
    assert "kb_name" in fields and fields["kb_name"].is_required()
    for optional in ("topic", "duration", "aspect", "requirements"):
        assert optional in fields
        assert not fields[optional].is_required()


def test_video_studio_llm_prompt_references_upstream_nodes():
    config = _build()
    llm = next(node for node in config.nodes if node.node_type == "llm")
    pick_id = str(next(n.id for n in config.nodes if n.title == "筛选视频素材"))
    batch_id = str(next(n.id for n in config.nodes if n.title == "批量分析素材"))
    assert f"{{{{#{pick_id}.materials#}}}}" in llm.prompt
    assert f"{{{{#{batch_id}.text#}}}}" in llm.prompt


def test_video_studio_tool_nodes_point_to_registered_tools():
    config = _build()
    tools = {
        (node.provider_id, node.tool_id)
        for node in config.nodes
        if node.node_type == "tool"
    }
    assert ("knowledge_base_tools", "list_knowledge_base_documents") in tools
    assert ("vision_tools", "video_batch_analyze") in tools
    assert ("video_edit_tools", "video_finish") in tools


def test_video_studio_edges_form_a_chain():
    config = _build()
    order = ["start", "tool", "code", "tool", "llm", "code", "tool", "end"]
    by_id = {str(node.id): node.node_type for node in config.nodes}
    # 边按声明顺序构成 8 节点线性链
    chain = [str(config.edges[0].source)]
    for edge in config.edges:
        chain.append(str(edge.target))
    assert len(chain) == len(order)
    assert [by_id[node_id] for node_id in chain] == order
