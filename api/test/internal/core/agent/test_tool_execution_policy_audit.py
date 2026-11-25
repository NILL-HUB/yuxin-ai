"""CI 守卫：全部内置工具都能解析出有效执行策略。

盘点复用 ``scripts/audit_tool_execution.collect_rows``（唯一权威：policy_for），
禁止再写第二套分类；新增工具若无法解析/字段非法会在这里直接失败。
"""
from __future__ import annotations

from scripts.audit_tool_execution import collect_rows

VALID_MODES = {"inline", "worker"}
VALID_KINDS = {"timed", "none"}


def test_every_builtin_tool_resolves_to_valid_policy():
    rows = collect_rows()

    assert rows, "未盘点出任何内置工具（providers/*.yaml 缺失或解析失败）"
    names = [row["name"] for row in rows]
    assert len(names) == len(set(names)), (
        "存在重复工具名（YAML 同名会让策略命中不可预测）："
        + ", ".join(sorted({name for name in names if names.count(name) > 1}))
    )
    for row in rows:
        assert row["execution_mode"] in VALID_MODES, row
        assert row["timeout_kind"] in VALID_KINDS, row
        if row["timeout_kind"] == "timed":
            assert int(row["timeout_ms"]) >= 100, row


def test_long_running_tools_have_no_front_timeout():
    """长任务工具不得套前台硬顶（与 _NO_TIMEOUT_NAMES 同步验证）。"""
    rows = {row["name"]: row for row in collect_rows()}

    for name in ("render_video", "video_finish", "video_deconstruct", "os_disk_cleanup"):
        assert name in rows, f"长任务工具 {name} 未登记在 providers YAML"
        assert rows[name]["timeout_kind"] == "none", rows[name]
