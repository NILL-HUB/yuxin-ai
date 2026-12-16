"""computer_action 工具的 ui_* 快速路径契约测试。"""

from __future__ import annotations

import json

from internal.core.tools.builtin_tools.providers.computer_control.computer_action import (
    ComputerActionInput,
    ComputerActionTool,
)


module = __import__(
    "internal.core.tools.builtin_tools.providers.computer_control.computer_action",
    fromlist=["_call_worker"],
)


def test_computer_action_schema_exposes_ui_fast_path_tokens():
    description = ComputerActionInput.model_fields["actions"].description or ""
    for token in (
        "ui_observe",
        "ui_click",
        "ui_set_value",
        "ui_execute_plan",
        "ui_screenshot_change",
        "stream_text",
        "dry_run",
        "loop_detected",
        "post_observe",
        "stop_on_error",
        "refresh_after",
        "roi_fraction",
    ):
        assert token in description, f"actions 描述缺少 ui_* 能力 token: {token}"


def test_computer_action_tool_description_mentions_ui_fast_path():
    tool_desc = ComputerActionTool().description
    assert "ui_observe" in tool_desc
    assert "ui_execute_plan" in tool_desc
    assert "不抢焦点" in tool_desc


def test_computer_action_forwards_ui_actions_and_returns_worker_result(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {
            "ok": True,
            "action_source": "uia_fast",
            "backend": "uia_fast",
            "results": [
                {
                    "ok": True,
                    "action": "ui_observe",
                    "stream_text": 'WINDOW "计算器"\n[0] Button "7" @10,10,100x30 interactive',
                    "strict_fingerprint": "abc",
                }
            ],
        }

    monkeypatch.setattr(module, "_call_worker", fake_call_worker)
    actions = [{"action": "ui_observe", "hwnd": 123}]
    result = json.loads(ComputerActionTool(requester="acct-1")._run(actions=actions))

    assert captured["actions"] == actions
    assert captured["target"] == "desktop"
    assert result["ok"] is True
    assert result["backend"] == "uia_fast"
    assert result["results"][0]["stream_text"].startswith('WINDOW "计算器"')
    assert "screenshot_base64" not in result
