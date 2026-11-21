"""产物提取与回填：让成片在对话里可见的两条通道。

覆盖两件事：
1. 从工具返回体（observation）提取 artifact —— 同步就绪产物的入口；
2. `notify_artifact_ready` 的持久化 + 推送 —— 异步产物完成后回填。
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.lib.helper import extract_output_artifacts
from internal.service import artifact_notification_service as ans


# ── 通道 1：从 observation 提取（同步就绪产物） ─────────────────────────────


def _thought(*, observation="", tool_input=None):
    return SimpleNamespace(
        event="agent_action",
        thought="",
        observation=observation,
        tool="render_video",
        tool_input=tool_input or {},
    )


def test_extracts_artifact_from_tool_observation():
    observation = (
        '{"ok": true, "mode": "local", "document_id": "d1", '
        '"artifact": {"name": "成片", "url": "https://cdn.example.com/a.mp4", '
        '"mime_type": "video/mp4", "extension": "mp4"}}'
    )

    artifacts = extract_output_artifacts([_thought(observation=observation)])

    assert len(artifacts) == 1
    assert artifacts[0]["url"] == "https://cdn.example.com/a.mp4"
    assert artifacts[0]["name"] == "成片"


def test_ignores_observation_without_artifact_field():
    """工具成功但无产物（如仅派发）不得凭空造出附件。"""
    observation = '{"ok": true, "dispatched": true, "task_id": "t1"}'

    assert extract_output_artifacts([_thought(observation=observation)]) == []


def test_ignores_failed_tool_observation():
    observation = '{"ok": false, "error": "渲染失败", "artifact": {"url": "https://x/a.mp4"}}'

    assert extract_output_artifacts([_thought(observation=observation)]) == []


def test_ignores_non_json_observation():
    """普通文本回答里就算有 mp4 链接也不得误判成产物。"""
    assert extract_output_artifacts(
        [_thought(observation="视频已生成：https://cdn.example.com/a.mp4")]
    ) == []


def test_tool_input_artifact_still_takes_precedence():
    """既有 deep_artifact_created 路径不受影响（回归保护）。"""
    thought = _thought(
        tool_input={"artifact": {"name": "旧路径", "url": "https://cdn.example.com/old.png"}}
    )

    artifacts = extract_output_artifacts([thought])

    assert artifacts[0]["url"] == "https://cdn.example.com/old.png"


def test_extracts_multiple_artifacts_from_tool_observation():
    """沙箱代码执行等工具一次生成多个文件：artifacts 数组须整批收下。"""
    observation = (
        '{"ok": true, "exit_code": 0, "output": "done", "artifacts": ['
        '{"name": "报表.csv", "url": "https://cdn.example.com/report.csv", "extension": "csv"},'
        '{"name": "图.png", "url": "https://cdn.example.com/chart.png", "extension": "png"},'
        '{"name": "无地址", "extension": "txt"}]}'
    )

    artifacts = extract_output_artifacts([_thought(observation=observation)])

    assert [artifact["url"] for artifact in artifacts] == [
        "https://cdn.example.com/report.csv",
        "https://cdn.example.com/chart.png",
    ]
    assert artifacts[0]["name"] == "报表.csv"


def test_merges_single_and_list_artifacts_from_one_observation():
    observation = (
        '{"ok": true, "artifact": {"name": "成片", "url": "https://cdn.example.com/a.mp4"},'
        ' "artifacts": [{"name": "字幕", "url": "https://cdn.example.com/a.srt"}]}'
    )

    artifacts = extract_output_artifacts([_thought(observation=observation)])

    assert [artifact["url"] for artifact in artifacts] == [
        "https://cdn.example.com/a.mp4",
        "https://cdn.example.com/a.srt",
    ]


# ── 通道 2：notify_artifact_ready 的两条腿 ─────────────────────────────────


def test_notify_returns_false_when_artifact_has_no_url():
    assert ans.notify_artifact_ready(
        account_id="acc", message_id="m1", conversation_id="c1", artifact={"name": "x"},
    ) is False


def test_notify_persists_and_pushes(monkeypatch):
    calls = {}

    def _persist(**kw):
        calls["persist"] = kw
        return True

    def _push(**kw):
        calls["push"] = kw
        return True

    monkeypatch.setattr(ans, "_persist_artifact_thought", _persist)
    monkeypatch.setattr(ans, "_push_artifact_ready", _push)

    result = ans.notify_artifact_ready(
        account_id="acc", message_id="m1", conversation_id="c1",
        artifact={"url": "https://cdn.example.com/a.mp4", "name": "成片"},
        tool="video_trim",
    )

    assert result is True
    assert calls["persist"]["message_id"] == "m1"
    assert calls["push"]["account_id"] == "acc"


def test_notify_succeeds_when_only_push_works(monkeypatch):
    """推送成功但落库失败仍算成功——用户在线的当下已能看到。"""
    monkeypatch.setattr(ans, "_persist_artifact_thought", lambda **kw: False)
    monkeypatch.setattr(ans, "_push_artifact_ready", lambda **kw: True)

    assert ans.notify_artifact_ready(
        account_id="acc", message_id="m1", conversation_id="c1",
        artifact={"url": "https://cdn.example.com/a.mp4"},
    ) is True


def test_persist_skips_when_message_id_missing(monkeypatch):
    """无 message_id 时没有可挂载对象，直接跳过落库（不抛错）。"""
    assert ans._persist_artifact_thought(
        account_id="acc", message_id="", conversation_id="c1",
        artifact={"url": "https://x/a.mp4"}, tool="t", title="",
    ) is False


def test_push_sends_unified_realtime_signal(monkeypatch):
    """成品就绪走统一实时信号（账号房间 + artifact_ready signal）。

    2026-11-22 起不再使用独立的 `artifact:<account_id>` 房间：所有会话级通知
    共用一条连接，signal 由服务端区分；这里锁死信号名与账号，防断链。
    """
    captured = {}

    def _publish(account_id, signal, payload=None):
        captured["account_id"] = account_id
        captured["signal"] = signal
        captured["data"] = payload or {}

    monkeypatch.setattr(
        "internal.service.realtime_signal_service.publish_realtime_signal", _publish
    )

    ok = ans._push_artifact_ready(
        account_id="acc-1", message_id="m1", conversation_id="c1",
        artifact={"url": "https://cdn.example.com/a.mp4"}, tool="video_trim", title="",
    )

    assert ok is True
    assert captured["account_id"] == "acc-1"
    assert captured["signal"] == "artifact_ready"
    assert captured["data"]["message_id"] == "m1"
    assert captured["data"]["artifact"]["url"] == "https://cdn.example.com/a.mp4"


def test_push_failure_is_swallowed(monkeypatch):
    """推送失败不得把已成功的任务带崩。"""

    def _boom(*args, **kwargs):
        raise RuntimeError("redis down")

    monkeypatch.setattr(
        "internal.service.realtime_signal_service.publish_realtime_signal", _boom
    )

    assert ans._push_artifact_ready(
        account_id="acc", message_id="m1", conversation_id="c1",
        artifact={"url": "https://x/a.mp4"}, tool="t", title="",
    ) is False
