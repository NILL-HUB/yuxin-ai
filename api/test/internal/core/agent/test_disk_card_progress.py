"""磁盘作业卡声明（`disk_card`）的提升机制单测（2026-10-19）。

约定：磁盘类工具（清理 / 软件搬家 / 磁盘整理）在结果 JSON 里声明
`disk_card: {"kind": "cleanup|mover|defrag", ...}`，Agent 层提升到用户面进度载荷 →
前端渲染成「现状数据 + 操作按钮」卡片（按钮点击把用户选择变成一条对话指令发回）。
工具只声明数据，不塞 UI 细节；判别字段是 `kind`（user_action/workbench 用 `type`）。
"""

import json
from uuid import uuid4

from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.core.agent.user_progress import build_tool_progress_thought


def test_extract_disk_card_reads_kinded_card():
    payload = json.dumps({
        "ok": True,
        "op": "scan",
        "disk_card": {"kind": "cleanup", "op": "scan", "items": [{"id": "user_temp"}]},
    })
    card = FunctionCallAgent._extract_disk_card(payload)
    assert card is not None
    assert card["kind"] == "cleanup"
    assert card["items"] == [{"id": "user_temp"}]


def test_extract_disk_card_ignores_plain_and_untyped_results():
    assert FunctionCallAgent._extract_disk_card("工具执行出错: boom") is None
    assert FunctionCallAgent._extract_disk_card(json.dumps({"ok": True})) is None
    # 缺 kind（判别字段）不成立
    assert FunctionCallAgent._extract_disk_card(json.dumps({"disk_card": {"op": "scan"}})) is None
    assert FunctionCallAgent._extract_disk_card(json.dumps({"disk_card": "cleanup"})) is None
    assert FunctionCallAgent._extract_disk_card(None) is None


def test_disk_card_does_not_leak_into_user_action_channel():
    """两个声明通道互不串味：disk_card 用 kind，user_action 用 type。"""
    payload = json.dumps({"disk_card": {"kind": "mover"}})
    assert FunctionCallAgent._extract_user_action(payload) is None
    payload = json.dumps({"user_action": {"type": "platform_login"}})
    assert FunctionCallAgent._extract_disk_card(payload) is None


def test_tool_progress_payload_carries_disk_card():
    thought = build_tool_progress_thought(
        task_id=uuid4(),
        event_id=uuid4(),
        tool_name="os_disk_cleanup",
        tool=None,
        status="success",
        disk_card={"kind": "cleanup", "op": "scan", "total_bytes": 1024},
    )
    progress = thought.tool_input["progress"]
    assert progress["disk_card"]["kind"] == "cleanup"
    assert progress["disk_card"]["total_bytes"] == 1024


def test_tool_progress_payload_omits_absent_disk_card():
    thought = build_tool_progress_thought(
        task_id=uuid4(), event_id=uuid4(), tool_name="os_disk_defrag", tool=None, status="success"
    )
    assert "disk_card" not in thought.tool_input["progress"]
