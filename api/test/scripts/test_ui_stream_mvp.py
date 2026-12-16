"""ui_stream_mvp 纯逻辑单测：文本流序列化、文本画投影、任务采样、增量 patch。

不依赖真实 UIA / 模型调用（真机测量由脚本 capture / grounding 子命令完成）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ui_stream_mvp import (  # noqa: E402
    build_tasks,
    compute_canvas_patch,
    compute_stream_patch,
    count_tokens,
    normalize_role,
    render_canvas,
    serialize_stream,
)


def _node(path: str, role: str, name: str, bbox: list[int], *, enabled: bool = True,
          offscreen: bool = False, value: str = "", interactive: bool | None = None) -> dict:
    from ui_stream_mvp import is_interactive_role

    return {
        "path": path,
        "role": role,
        "name": name,
        "bbox": bbox,
        "enabled": enabled,
        "offscreen": offscreen,
        "value": value,
        "interactive": is_interactive_role(role) if interactive is None else interactive,
    }


def test_normalize_role_strips_control_suffix():
    assert normalize_role("ButtonControl") == "Button"
    assert normalize_role("DocumentControl") == "Document"
    assert normalize_role("Window") == "Window"
    assert normalize_role("") == "Unknown"


def test_serialize_stream_filters_empty_panes_and_keeps_ids():
    nodes = [
        _node("root", "Window", "记事本", [0, 0, 800, 600]),
        _node("0", "Pane", "", [0, 0, 800, 600]),
        _node("1", "Button", "保存", [700, 10, 760, 40]),
        _node("2", "Edit", "文件名", [10, 50, 300, 80], value="a\"b\nc"),
        _node("3", "Pane", "面板", [0, 0, 10, 10], enabled=False),
        _node("4", "Pane", "离屏隐藏", [0, 0, 10, 10], offscreen=True),
        _node("5", "Pane", "零尺寸", [0, 0, 0, 0]),
    ]
    stream = serialize_stream(nodes, "记事本", [0, 0, 800, 600])
    text = stream["text"]
    assert "WINDOW" in text and "记事本" in text
    assert "[0] Window" in text
    assert "保存" in text
    assert "面板" in text
    # 空 Pane / 离屏 / 零尺寸不进流；保留 4 条：root、Button、Edit、disabled Pane
    assert stream["stats"]["included_elements"] == 4
    assert "离屏隐藏" not in text and "零尺寸" not in text
    # value 被清洗（换行/引号）并标注在 Edit 行
    assert 'val="a\'b c"' in text
    # 禁用标记
    assert "disabled" in text
    # id 连续且从 0 开始
    assert [line["id"] for line in stream["lines"]] == [0, 1, 2, 3]
    assert stream["stats"]["chars"] == len(text)
    assert stream["stats"]["tokens_o200k"] > 0


def test_render_canvas_markers_and_wide_char_alignment():
    def wcwidth(s: str) -> int:
        try:
            from wcwidth import wcswidth
            return wcswidth(s)
        except Exception:
            return len(s)

    elements = [
        {"id": 3, "role": "Button", "name": "保存", "bbox_xywh": [700, 10, 60, 30],
         "interactive": True, "enabled": True, "offscreen": False},
        {"id": 4, "role": "Button", "name": "取消", "bbox_xywh": [600, 10, 60, 30],
         "interactive": True, "enabled": True, "offscreen": False},
        {"id": 5, "role": "Pane", "name": "文本区域", "bbox_xywh": [10, 80, 700, 400],
         "interactive": False, "enabled": True, "offscreen": False},
    ]
    canvas = render_canvas("记事本窗口", [0, 0, 800, 600], elements, cols=60, max_rows=30)
    assert canvas["stats"]["drawn_elements"] == 2
    assert set(canvas["visible_ids"]) == {3, 4}
    lines = canvas["text"].splitlines()
    assert len(lines) == canvas["rows"]
    # 每一行显示宽度必须等于 cols（中文宽字符对齐）
    for line in lines:
        assert wcwidth(line) == canvas["cols"], f"width mismatch: {line!r} -> {wcwidth(line)}"
    assert "#3" in canvas["text"] and "#4" in canvas["text"]
    assert canvas["text"].startswith("+-")
    assert "记事本窗口" in lines[0]


def test_render_canvas_collisions_are_reported_not_dropped_silently():
    # 20 个元素挤在同一格 → 部分必然放不下；统计要如实记录
    elements = [
        {"id": i, "role": "Button", "name": f"按钮{i}", "bbox_xywh": [100, 100, 20, 20],
         "interactive": True, "enabled": True, "offscreen": False}
        for i in range(20)
    ]
    canvas = render_canvas("密集测试", [0, 0, 800, 600], elements, cols=40, max_rows=20, max_elements=20)
    st = canvas["stats"]
    assert st["drawn_elements"] + st["omitted_elements"] == 20
    assert st["omitted_elements"] > 0


def test_build_tasks_skips_duplicate_names_disabled_and_offscreen():
    nodes = [
        _node("0", "Button", "保存", [10, 10, 80, 40]),
        _node("1", "Button", "保存", [100, 10, 170, 40]),   # 重名 → 都排除
        _node("2", "Button", "关闭", [200, 10, 260, 40]),
        _node("3", "Button", "禁用", [10, 60, 80, 90], enabled=False),
        _node("4", "Button", "离屏", [10, 100, 80, 130], offscreen=True),
        _node("5", "Pane", "不是按钮", [10, 140, 80, 170]),
        _node("6", "Edit", "输入框", [10, 180, 80, 210]),
    ]
    stream = serialize_stream(nodes, "测试", [0, 0, 400, 300])
    tasks = build_tasks(nodes, stream["lines"], "test", [0, 0, 400, 300])
    assert [t["target_name"] for t in tasks] == ["关闭"]
    task = tasks[0]
    line = next(l for l in stream["lines"] if l["path"] == "2")
    assert task["target_id"] == line["id"]
    assert task["instruction"] == "点击按钮「关闭」"


def test_compute_stream_patch_value_change_and_added_removed():
    before = [
        _node("0", "Window", "计算器", [0, 0, 400, 500]),
        _node("1", "Text", "Display is 0", [20, 20, 200, 40]),
        _node("2", "Button", "Seven", [10, 100, 60, 140]),
    ]
    after = [
        _node("0", "Window", "计算器", [0, 0, 400, 500]),
        _node("1", "Text", "Display is 7", [20, 20, 200, 40]),
        _node("2", "Button", "Seven", [10, 100, 60, 140]),
        _node("3", "Button", "Clear", [70, 100, 130, 140]),
    ]
    patch = compute_stream_patch(before, after, "计算器", [0, 0, 400, 500])
    assert patch["changed"] == 1
    assert patch["added"] == 1
    assert patch["removed"] == 0
    assert "Display is 7" in patch["patch_text"]
    assert "Clear" in patch["patch_text"]
    assert patch["patch_tokens_o200k"] > 0
    # 空变更 → patch 极小
    same = compute_stream_patch(before, before, "计算器", [0, 0, 400, 500])
    assert same["added"] == same["removed"] == same["changed"] == 0


def test_compute_canvas_patch_counts_changed_rows():
    before = "abc\ndef\nghi"
    after = "abc\nDEF\nghi\njkl"
    patch = compute_canvas_patch(before, after)
    assert patch["changed_rows"] == 2
    assert "~2: DEF" in patch["patch_text"]
    assert "~4: jkl" in patch["patch_text"]
    assert patch["patch_tokens_o200k"] > 0


def test_count_tokens_handles_chinese_and_empty():
    assert count_tokens("")["o200k_base"] == 0
    assert count_tokens("保存")["o200k_base"] >= 1
    toks = count_tokens("Hello 世界 [1] Button \"保存\"")
    assert toks["cl100k_base"] >= 1 and toks["o200k_base"] >= 1


def test_render_empty_elements_produces_frame():
    canvas = render_canvas("空窗口", [0, 0, 800, 600], [], cols=40, max_rows=20)
    lines = canvas["text"].splitlines()
    assert lines[0].startswith("+-") and lines[-1].startswith("+-")
    assert canvas["stats"]["drawn_elements"] == 0


@pytest.mark.parametrize("text,expected", [('{"id": 12}', 12), ('```json\n{"id": "3"}\n```', 3),
                                           ("答案是 #7", 7), ("元素编号 9", 9)])
def test_parse_grounding_id_variants(text, expected):
    from ui_stream_mvp import _parse_grounding_id

    assert _parse_grounding_id(text) == expected
