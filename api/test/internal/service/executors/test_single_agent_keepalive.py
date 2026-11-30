"""长任务心跳必须播报「可读进度」，不能是内部黑话。

## 真实抱怨（2026-11-30 用户 C 原话）

> 海报第一次问我发哪儿，我还没来得及回，它就卡了七分钟。

实测 run ``9789d8e3``：生成图片耗时 135 秒，期间首屏只循环输出
「系统自动化任务执行中，请稍候，我会持续更新状态。」（28 次）。
用户既不知道在等什么，也不知道还要等多久，只能判断为卡死。

## 修复后的期望

- 有耗时工具在跑：播报「正在生成图片，已等 1 分 20 秒」这类可读进度；
- 纯推理阶段（无工具）：说「正在整理思路」，不用内部术语；
- **绝不**把内部工具名（`qwen_image_text_to_image`）直接抛给用户。
"""
import json

from internal.core.agent.entities.queue_entity import QueueEvent
from internal.service.executors import single_agent_executor as module


def _payload(sse: str) -> dict:
    for line in sse.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError("SSE 无 data 行")


def test_keepalive_without_activity_avoids_internal_jargon():
    sse = module.SingleAgentExecutor._keepalive_sse("conv", "msg")
    text = _payload(sse)["thought"]
    assert "系统自动化任务" not in text
    assert "正在整理思路" in text


def test_keepalive_reports_readable_action_and_elapsed(monkeypatch):
    """有耗时工具在跑时播报可读动作 + 已等时长。"""
    clock = {"t": 1000.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["t"])

    activity = {"label": "正在生成图片", "since": 1000.0}
    clock["t"] = 1000.0 + 80  # 已等 80 秒
    sse = module.SingleAgentExecutor._keepalive_sse("conv", "msg", activity=activity)
    text = _payload(sse)["thought"]

    assert "正在生成图片" in text
    assert "1 分 20 秒" in text
    assert "系统自动化任务" not in text


def test_keepalive_hints_can_stop_when_very_long(monkeypatch):
    """超过 10 分钟时提示可以停止，而不是无限沉默。"""
    clock = {"t": 0.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["t"])
    clock["t"] = 700.0
    activity = {"label": "正在生成图片", "since": 0.0}
    text = _payload(
        module.SingleAgentExecutor._keepalive_sse("c", "m", activity=activity)
    )["thought"]
    assert "点停止" in text


def test_remember_activity_maps_tool_to_readable_label():
    class _Thought:
        tool = "qwen_image_text_to_image"
        event = QueueEvent.AGENT_ACTION

    activity: dict = {}
    module._remember_activity(activity, _Thought(), QueueEvent.AGENT_ACTION.value)
    assert activity["label"] == "正在生成图片"
    assert activity["since"] > 0


def test_remember_activity_ignores_unknown_tool():
    """未知工具不更新动作（避免把内部工具名抛给用户）。"""

    class _Thought:
        tool = "some_internal_tool_v2"
        event = QueueEvent.AGENT_ACTION

    activity: dict = {}
    module._remember_activity(activity, _Thought(), QueueEvent.AGENT_ACTION.value)
    assert activity.get("label", "") == ""
