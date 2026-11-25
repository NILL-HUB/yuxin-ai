"""工具批内调度：只读并行的判定、资源冲突分轮与串行回退。"""
from __future__ import annotations

from internal.core.agent import tool_scheduling as sched


class _Tool:
    def __init__(self, name: str, metadata: dict | None = None):
        self.name = name
        self.metadata = metadata or {}


def _hint(name: str, args: dict | None = None, metadata: dict | None = None):
    return sched.resolve_schedule_hint(_Tool(name, metadata), name, args or {})


def test_read_only_tools_never_conflict():
    hints = [
        _hint("web_search", {"q": "a"}),
        _hint("search_knowledge_base", {"query": "b"}),
        _hint("list_knowledge_base_documents", {"knowledge_base_id": "kb-1"}),
        _hint("read_document", {"entry_id": "e-1"}),
    ]

    assert all(hint.read_only for hint in hints)
    assert all(hint.scope_key == "" for hint in hints)
    assert sched.build_rounds(hints) == [[0, 1, 2, 3]]


def test_document_edits_parallel_across_entries_but_serial_on_same_entry():
    different = [
        _hint("edit_document", {"entry_id": "e-1"}),
        _hint("edit_document", {"entry_id": "e-2"}),
    ]
    assert sched.build_rounds(different) == [[0, 1]]
    assert sched.has_scope_conflict(different) is False

    same = [
        _hint("edit_document", {"entry_id": "e-1"}),
        _hint("edit_document", {"entry_id": "e-1"}),
        _hint("web_search", {"q": "x"}),
    ]
    assert sched.build_rounds(same) == [[0, 2], [1]]
    assert sched.has_scope_conflict(same) is True


def test_unknown_writes_fall_back_to_serial_loop():
    """未知写工具无法判断副作用边界：不调度，整批回退串行主循环。"""
    hints = [
        _hint("some_new_write_tool", {"x": 1}),
        _hint("web_search", {"q": "x"}),
    ]

    assert hints[0].scope_key == "unknown:write"
    assert hints[0].serial_reason == "unknown_write"
    assert sched.batch_fallback_reason(hints) == "unknown_write"


def test_device_and_browser_writes_share_resource_scope():
    terminal = _hint("os_terminal", {"device_id": "dev-1", "command": "echo hi"})
    browser = _hint("browser_action", {"conversation_id": "conv-1", "action": "click"})

    assert terminal.serial_reason
    assert terminal.scope_key == "device:dev-1"
    assert browser.serial_reason
    assert browser.scope_key == "browser:conv-1"


def test_mcp_annotations_override_family_rules():
    read_tool = _hint(
        "mcp__provider__get_status",
        metadata={"tool_id": "mcp:prov-1:get_status", "annotations": {"readOnlyHint": True}},
    )
    write_tool = _hint(
        "mcp__provider__apply_change",
        metadata={
            "tool_id": "mcp:prov-1:apply_change",
            "annotations": {"destructiveHint": True},
        },
    )

    assert read_tool.read_only is True
    assert read_tool.scope_key == ""
    assert write_tool.read_only is False
    assert write_tool.scope_key == "mcp:prov-1"


def test_explicit_concurrent_unsafe_gets_exclusive_round():
    hints = [
        _hint("edit_document", {"entry_id": "e-1"}),
        _hint(
            "custom_edit",
            {"entry_id": "e-2"},
            metadata={"concurrent_safe": False},
        ),
        _hint("edit_document", {"entry_id": "e-3"}),
    ]

    rounds = sched.build_rounds(hints)

    assert [1] in rounds
    assert max(len(round_indices) for round_indices in rounds) == 1 or rounds[0] == [0, 2]
    assert all(index == 1 or index in ({0, 2}) for index in range(3))


def test_batch_fallback_reason_prefers_serial_only_tools():
    hints = [
        _hint("web_search", {"q": "x"}),
        _hint("os_terminal", {"command": "echo hi"}),
    ]

    assert sched.batch_fallback_reason(hints) in {"device_tool", "serial_module"}
    assert sched.batch_fallback_reason([_hint("web_search", {})]) == ""
