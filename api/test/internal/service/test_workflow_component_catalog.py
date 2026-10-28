"""工作流组件契约与目录统计。"""

from uuid import uuid4

from internal.core.workflow.entities.node_entity import NodeType
from internal.service.workflow_service import WorkflowService


def test_extract_component_contract_from_graph():
    graph = {
        "nodes": [
            {
                "node_type": NodeType.START.value,
                "inputs": [
                    {"name": "query", "type": "string", "required": True, "description": "问题"},
                    {"name": "lang", "type": "string", "required": False, "description": ""},
                ],
            },
            {
                "node_type": NodeType.END.value,
                "outputs": [
                    {"name": "answer", "type": "string", "description": "结果"},
                ],
            },
        ]
    }

    contract = WorkflowService.extract_component_contract(graph)

    assert [item["name"] for item in contract["inputs"]] == ["query", "lang"]
    assert contract["inputs"][0]["required"] is True
    assert [item["name"] for item in contract["outputs"]] == ["answer"]
    assert "invalid_input" in contract["error_codes"]


def test_extract_component_contract_tolerates_empty_graph():
    contract = WorkflowService.extract_component_contract(None)

    assert contract["inputs"] == []
    assert contract["outputs"] == []
    assert contract["error_codes"]
