"""工作流组件契约与目录统计。"""

from datetime import date, datetime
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


def test_merge_component_call_stats_maps_calls_success_and_last_called():
    workflow_id = uuid4()
    last_called = datetime(2026, 11, 27, 13, 5, 0)

    stats, last_map = WorkflowService._merge_component_call_stats(
        stats_rows=[(workflow_id, 8, 4200.6)],
        success_rows=[(workflow_id, 7)],
        last_rows=[(workflow_id, last_called)],
    )

    assert stats[str(workflow_id)] == {"calls": 8, "success": 7, "avg_latency_ms": 4200}
    assert last_map[str(workflow_id)] == last_called


def test_merge_component_call_stats_handles_empty_and_missing_success():
    workflow_id = uuid4()

    stats, last_map = WorkflowService._merge_component_call_stats(
        stats_rows=[(workflow_id, 3, None)],
        success_rows=[],
        last_rows=[],
    )

    assert stats[str(workflow_id)] == {"calls": 3, "success": 0, "avg_latency_ms": 0}
    assert last_map == {}


def test_diff_component_contract_reports_added_and_removed_fields():
    current = {
        "inputs": [
            {"name": "query", "type": "string", "required": True},
            {"name": "msg", "type": "string", "required": False},
        ],
        "outputs": [{"name": "answer", "type": "string"}],
    }
    pending = {
        "inputs": [
            {"name": "query", "type": "string", "required": True},
            {"name": "aspect", "type": "string", "required": True},
        ],
        "outputs": [{"name": "report", "type": "string"}],
    }

    diff = WorkflowService.diff_component_contract(current, pending)

    assert diff == {
        "added_inputs": ["aspect"],
        "removed_inputs": ["msg"],
        "added_outputs": ["report"],
        "removed_outputs": ["answer"],
    }


def test_diff_component_contract_handles_identical_and_empty():
    contract = {"inputs": [{"name": "query"}], "outputs": []}

    assert WorkflowService.diff_component_contract(contract, contract) == {
        "added_inputs": [],
        "removed_inputs": [],
        "added_outputs": [],
        "removed_outputs": [],
    }
    assert WorkflowService.diff_component_contract(None, None) == {
        "added_inputs": [],
        "removed_inputs": [],
        "added_outputs": [],
        "removed_outputs": [],
    }


def test_build_daily_series_fills_empty_days_and_accepts_datetime():
    series = WorkflowService.build_daily_series(
        day_rows=[(datetime(2026, 11, 25, 8, 30), 3)],
        success_day_rows=[(date(2026, 11, 25), 2)],
        days=5,
        end_date=date(2026, 11, 27),
    )

    assert series["dates"] == ["11-23", "11-24", "11-25", "11-26", "11-27"]
    assert series["calls"] == [0, 0, 3, 0, 0]
    assert series["success"] == [0, 0, 2, 0, 0]


def test_build_daily_series_ignores_out_of_range_rows():
    series = WorkflowService.build_daily_series(
        day_rows=[(date(2026, 10, 1), 9), (date(2026, 11, 27), 1)],
        success_day_rows=[],
        days=3,
        end_date=date(2026, 11, 27),
    )

    assert series["dates"] == ["11-25", "11-26", "11-27"]
    assert series["calls"] == [0, 0, 1]
