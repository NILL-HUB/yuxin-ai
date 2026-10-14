"""工具「需要用户做个动作」的提升机制单测（2026-10-14）。

背景：平台登录入口此前只在「本地设备」面板里，用户找不到。约定：工具结果可含
`user_action`（如 `{"type": "platform_login", "platform": "xhs"}`），Agent 层把它提升到
用户面进度载荷 → 前端在**对话内**渲染成可点击卡片。工具只声明，不塞 UI 细节。
"""

import json
from uuid import uuid4

from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.core.agent.user_progress import build_tool_progress_thought


def test_extract_user_action_reads_typed_action():
    payload = json.dumps({"ok": False, "user_action": {"type": "platform_login", "platform": "xhs"}})
    action = FunctionCallAgent._extract_user_action(payload)
    assert action == {"type": "platform_login", "platform": "xhs"}


def test_extract_user_action_ignores_plain_and_untyped_results():
    assert FunctionCallAgent._extract_user_action("工具执行出错: boom") is None
    assert FunctionCallAgent._extract_user_action(json.dumps({"ok": True})) is None
    assert FunctionCallAgent._extract_user_action(json.dumps({"user_action": {"platform": "xhs"}})) is None
    assert FunctionCallAgent._extract_user_action(json.dumps({"user_action": "login"})) is None
    assert FunctionCallAgent._extract_user_action(None) is None


def test_tool_progress_payload_carries_user_action():
    thought = build_tool_progress_thought(
        task_id=uuid4(),
        event_id=uuid4(),
        tool_name="platform_login",
        tool=None,
        status="error",
        reason="error",
        user_action={"type": "platform_login", "platform": "xhs"},
    )
    progress = thought.tool_input["progress"]
    assert progress["user_action"] == {"type": "platform_login", "platform": "xhs"}


def test_tool_progress_payload_omits_absent_user_action():
    thought = build_tool_progress_thought(
        task_id=uuid4(), event_id=uuid4(), tool_name="video_finish", tool=None, status="success"
    )
    assert "user_action" not in thought.tool_input["progress"]
