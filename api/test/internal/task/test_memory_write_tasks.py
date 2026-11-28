"""记忆写入任务的参数透传守卫（接线层，不是 service 层）。

2026-11-28 实测断链：`MemoryWriteDispatcher` 已传 `source_kind` /
`fact_confidence` / `image_urls`，但 `_write_memory_impl` 的签名没接这三个
参数 → Celery 每轮 `TypeError: unexpected keyword argument 'source_kind'`，
重试 4 次后失败，带图记忆永远写不进去。单测只测 `MemoryWriteService`，
恰好绕过了这一层接线，所以必须在此守住。
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from internal.task import memory_write_tasks as tasks


def _run_impl(**overrides):
    captured: dict = {}

    def fake_invoke_write(**kwargs):
        captured.update(kwargs)
        return {"ok": True}

    fake_db = MagicMock()
    fake_db.session.get.return_value = object()

    payload = {
        "subject": "user",
        "query": "这张图里是什么",
        "ai_response": "海边沙滩上有一只拉布拉多",
        "conversation_id": "",
        "account_id": "acc-1",
    }
    payload.update(overrides)

    with (
        patch.object(tasks, "_invoke_write", fake_invoke_write),
        patch.object(tasks, "_maybe_trigger_emergence"),
        patch("internal.extension.database_extension.db", fake_db),
    ):
        result = tasks._write_memory_impl(**payload)
    return result, captured


def test_forwards_multimodal_fields():
    result, captured = _run_impl(
        source_kind="system_observation",
        fact_confidence=0.7,
        image_urls=["https://example.com/a.jpg"],
        audio_urls=["https://example.com/a.mp3"],
    )

    assert result == {"ok": True}
    assert captured["source_kind"] == "system_observation"
    assert captured["fact_confidence"] == 0.7
    assert captured["image_urls"] == ["https://example.com/a.jpg"]
    assert captured["audio_urls"] == ["https://example.com/a.mp3"]


def test_defaults_when_fields_absent():
    _result, captured = _run_impl()

    assert captured["source_kind"] == "user_message"
    assert captured["fact_confidence"] == 0.9
    assert captured["image_urls"] == []
    assert captured["audio_urls"] == []


def test_schedule_source_skips_without_calling_write():
    called = {"n": 0}

    def fake_invoke_write(**kwargs):
        called["n"] += 1
        return {}

    with (
        patch.object(tasks, "_invoke_write", fake_invoke_write),
        patch("internal.extension.database_extension.db", MagicMock()),
    ):
        result = tasks._write_memory_impl(
            subject="user",
            query="现在是定时任务的执行时刻",
            ai_response="x",
            conversation_id="",
            account_id="acc-1",
            invoke_from="schedule",
        )

    assert result == {"skipped": "schedule_session"}
    assert called["n"] == 0
