"""create_talking_video 工具测试（替身任务，不触百炼/Celery）。"""
import json
import uuid

import internal.task.talking_video_tasks as tasks_module
from internal.core.tools.builtin_tools.providers.talking_video_tools import (
    create_talking_video,
)


class _FakeAsyncResult:
    id = "task-123"


def _patch_task(monkeypatch):
    captured: dict = {}

    class _FakeTask:
        @staticmethod
        def delay(account_id, params):
            captured["account_id"] = account_id
            captured["params"] = params
            return _FakeAsyncResult()

    monkeypatch.setattr(tasks_module, "talking_video_generate_task", _FakeTask)

    # 按秒预扣是提交前置（2026-11-06 计费落地）：测试账号不存在时必须替身放行，
    # 否则走 _fail("算力不足...")，测不到参数归一化这条主链路。
    import internal.service.talking_video_billing_service as billing_module

    monkeypatch.setattr(
        billing_module,
        "precharge",
        lambda *a, **k: {
            "allowed": True,
            "resource_id": "res-1",
            "precharged_credits": 10,
        },
    )
    return captured


def test_dispatches_with_normalized_params(monkeypatch):
    captured = _patch_task(monkeypatch)
    tool = create_talking_video(account_id=str(uuid.uuid4()))
    payload = json.loads(
        tool._run(
            script="大家好，我是小钰。",
            source_video=str(uuid.uuid4()),
            voice="unknown-voice",
            aspect="9:16",
            resolution="720p",
            message_id="m1",
            conversation_id="c1",
        )
    )

    assert payload["ok"] is True
    assert payload["task_id"] == "task-123"
    params = captured["params"]
    assert params["voice"] == "unknown-voice"  # 音色由通道在运行时校验
    assert params["provider"] == "auto"
    assert params["resolution"] == "720P"
    assert params["message_id"] == "m1"
    assert params["conversation_id"] == "c1"


def test_rejects_empty_script_or_missing_source(monkeypatch):
    _patch_task(monkeypatch)
    tool = create_talking_video(account_id=str(uuid.uuid4()))

    empty = json.loads(tool._run(script="", source_video="e1"))
    assert empty["ok"] is False and "文稿" in empty["error"]

    no_source = json.loads(tool._run(script="内容", source_video=""))
    assert no_source["ok"] is False and "素材" in no_source["error"]


def test_rejects_oversized_script_and_bad_aspect(monkeypatch):
    _patch_task(monkeypatch)
    tool = create_talking_video(account_id=str(uuid.uuid4()))

    too_long = json.loads(tool._run(script="字" * 900, source_video="e1"))
    assert too_long["ok"] is False and "文稿过长" in too_long["error"]

    bad_aspect = json.loads(
        tool._run(script="内容", source_video="e1", aspect="2:1")
    )
    assert bad_aspect["ok"] is False and "画面比例" in bad_aspect["error"]

    bad_provider = json.loads(
        tool._run(script="内容", source_video="e1", provider="unknown")
    )
    assert bad_provider["ok"] is False and "生成通道" in bad_provider["error"]


def test_factory_passes_conversation_context():
    tool = create_talking_video(
        account_id="acc-1", message_id="msg-1", conversation_id="conv-1"
    )
    assert tool.account_id == "acc-1"
    assert tool.message_id == "msg-1"
    assert tool.conversation_id == "conv-1"
