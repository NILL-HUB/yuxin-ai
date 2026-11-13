"""投递分级（P3-14）：动态流 / 实时提醒 / 强制确认。"""

import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from internal.service.proactive_delivery_service import (
    ProactiveDeliveryService,
    proactive_feed_room,
)


def _service():
    session = MagicMock()
    return ProactiveDeliveryService(session=session), session


def _item(**overrides):
    base = dict(
        id="feed-1",
        owner_account_id="account-1",
        kind="schedule_result",
        title="定时任务完成",
        summary="已生成周报",
        reason="你交代的事已完成",
        priority="normal",
        status="unread",
        payload={},
        created_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_shadow_item_is_not_delivered():
    service, session = _service()

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ) as emit:
        outcome = service.deliver(_item(status="shadow", payload={"delivery_level": 3}))

    assert outcome.level == 0
    assert outcome.channels == []
    emit.assert_not_called()
    session.add.assert_not_called()


def test_level_one_only_records_in_app_channel():
    service, session = _service()

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ) as emit:
        outcome = service.deliver(_item(payload={"delivery_level": 1}))

    assert outcome.level == 1
    assert outcome.channels == ["in_app"]
    assert outcome.skipped == {}
    emit.assert_not_called()
    session.commit.assert_called()


def test_level_two_emits_realtime_notification():
    service, _ = _service()
    item = _item(payload={"delivery_level": 2})

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ) as emit:
        outcome = service.deliver(item)

    assert outcome.channels == ["in_app", "ws"]
    emit.assert_called_once()
    room, payload = emit.call_args.args
    assert room == proactive_feed_room("account-1")
    assert payload["id"] == "feed-1"
    assert payload["requires_ack"] is False
    assert emit.call_args.kwargs["event"] == "proactive_feed_notification"


def test_level_three_requires_ack_and_is_clamped():
    service, _ = _service()
    item = _item(payload={})

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ) as emit:
        outcome = service.deliver(item, level=9)

    assert outcome.level == 3
    assert emit.call_args.args[1]["requires_ack"] is True


@pytest.fixture(autouse=True)
def _disable_email(monkeypatch):
    """本文件聚焦 **WS 通道**语义；email 通道（2026-11 新加）单独屏蔽。

    生产在 `delivery_level=2` 时并行投 ws + email，若不屏蔽，`skipped` 里会多出
    `{"email": "..."}`，断言永远对不上（实测 3 条红）。
    """
    from internal.service import proactive_delivery_service as mod

    monkeypatch.setattr(
        mod.ProactiveDeliveryService, "_deliver_email", lambda self, item: (False, "")
    )


def test_ws_failure_degrades_to_feed_only():
    service, session = _service()

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user",
        side_effect=RuntimeError("redis down"),
    ):
        outcome = service.deliver(_item(payload={"delivery_level": 2}))

    assert outcome.channels == ["in_app"]
    assert outcome.skipped == {"ws": "ws_unavailable"}
    session.commit.assert_called()


def test_missing_account_skips_ws():
    service, _ = _service()

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ) as emit:
        outcome = service.deliver(
            _item(owner_account_id=None, payload={"delivery_level": 2})
        )

    assert outcome.skipped == {"ws": "missing_account"}
    emit.assert_not_called()


def test_invalid_level_falls_back_to_feed():
    service, _ = _service()

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ) as emit:
        outcome = service.deliver(_item(payload={"delivery_level": "not-a-number"}))

    assert outcome.level == 1
    emit.assert_not_called()


def test_delivery_result_is_written_back_to_payload():
    service, session = _service()
    item = _item(payload={"delivery_level": 2})

    with patch(
        "internal.lib.websocket_manager.ws_manager.emit_notification_to_user"
    ):
        service.deliver(item)

    assert item.payload["delivery"]["level"] == 2
    assert item.payload["delivery"]["channels"] == ["in_app", "ws"]
    session.add.assert_called_once_with(item)
