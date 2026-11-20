"""工具结果截断：单条工具输出必须有上限，否则会撑爆上下文（125 万 tokens 事故）。"""

from internal.lib.tool_result_limits import MAX_TOOL_RESULT_CHARS, clamp_tool_result


def test_short_result_passes_through():
    text = '{"ok": true, "items": [1, 2, 3]}'
    assert clamp_tool_result(text, tool_name="t") == text


def test_long_result_is_clamped_with_marker():
    raw = "A" * (MAX_TOOL_RESULT_CHARS + 50_000) + "TAIL_MARK"
    out = clamp_tool_result(raw, tool_name="audit_list")
    assert len(out) < MAX_TOOL_RESULT_CHARS + 600
    assert "结果过长已截断" in out
    # 头部保留（主要信息）与尾部保留（合计/分页字段）
    assert out.startswith("A" * 100)
    assert "TAIL_MARK" in out
    assert "audit_list" in out


def test_boundary_length_not_clamped():
    raw = "B" * MAX_TOOL_RESULT_CHARS
    assert clamp_tool_result(raw) == raw


def test_empty_and_none_are_safe():
    assert clamp_tool_result("") == ""
    assert clamp_tool_result(None) == ""
