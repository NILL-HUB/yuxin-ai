import asyncio
from types import SimpleNamespace
from uuid import uuid4

from internal.exception import UnauthorizedException
from internal.extension.websocket_handlers import (
    handle_connect,
    handle_subscribe_realtime,
    register_socketio_handlers,
)


def _run(coro):
    return asyncio.run(coro)


def test_handle_connect_should_bind_authenticated_sid(monkeypatch):
    account_id = uuid4()
    add_calls: list[tuple[str, object]] = []

    monkeypatch.setattr(
        "internal.extension.websocket_handlers._resolve_socket_account_id",
        lambda auth=None: account_id,
    )
    monkeypatch.setattr(
        "internal.extension.websocket_handlers.ws_manager",
        SimpleNamespace(add_connection=lambda sid, resolved_account_id: add_calls.append((sid, resolved_account_id))),
    )

    result = _run(handle_connect("sid-1", None, {"token": "jwt-token"}))

    assert result is None
    assert add_calls == [("sid-1", account_id)]


def test_handle_connect_should_reject_invalid_token(monkeypatch):
    monkeypatch.setattr(
        "internal.extension.websocket_handlers._resolve_socket_account_id",
        lambda auth=None: (_ for _ in ()).throw(UnauthorizedException("bad token")),
    )
    monkeypatch.setattr(
        "internal.extension.websocket_handlers.ws_manager",
        SimpleNamespace(add_connection=lambda *_args, **_kwargs: None),
    )

    result = _run(handle_connect("sid-2", None, {"token": "bad-token"}))

    assert result is False


def test_handle_subscribe_realtime_should_enter_account_room(monkeypatch):
    """统一实时信号：单房间 realtime:<account_id>（所有会话级通知共用）。"""
    account_id = uuid4()
    subscribe_calls: list[tuple[str, str]] = []
    room_calls: list[tuple[str, str]] = []

    async def fake_enter_room(sid, room):
        room_calls.append((sid, room))

    monkeypatch.setattr(
        "internal.extension.websocket_handlers.ws_manager",
        SimpleNamespace(
            get_connection=lambda sid: SimpleNamespace(account_id=account_id, sid=sid),
            subscribe_notification=lambda sid, channel: subscribe_calls.append((sid, channel)),
        ),
    )
    monkeypatch.setattr(
        "internal.extension.socketio_extension.get_socketio",
        lambda: SimpleNamespace(enter_room=fake_enter_room),
    )

    result = _run(handle_subscribe_realtime("sid-3", None))

    expected_channel = f"realtime:{account_id}"
    assert result == {"ok": True, "channel": expected_channel}
    assert subscribe_calls == [("sid-3", expected_channel)]
    assert room_calls == [("sid-3", expected_channel)]


def test_handle_subscribe_realtime_should_reject_unauthenticated_sid(monkeypatch):
    monkeypatch.setattr(
        "internal.extension.websocket_handlers.ws_manager",
        SimpleNamespace(
            get_connection=lambda _sid: None,
            subscribe_notification=lambda *_args, **_kwargs: None,
        ),
    )

    result = _run(handle_subscribe_realtime("sid-5", None))

    assert result == {"ok": False, "error": "unauthorized"}


def test_register_socketio_handlers_should_bind_expected_events():
    event_calls: list[tuple[str, str]] = []

    class FakeSocketIO:
        def on(self, event: str):
            def deco(handler):
                event_calls.append((event, handler.__name__))
                return handler

            return deco

    register_socketio_handlers(FakeSocketIO())

    assert event_calls == [
        ("connect", "handle_connect"),
        ("disconnect", "handle_disconnect"),
        ("subscribe_message", "handle_subscribe_message"),
        ("unsubscribe_message", "handle_unsubscribe_message"),
        # 统一实时信号（会话级通知 + 状态信号共用一个房间）
        ("subscribe_realtime", "handle_subscribe_realtime"),
        ("unsubscribe_realtime", "handle_unsubscribe_realtime"),
        # 设备定向通知（手机端遥控）：房间 device:<device_id>，订阅前校验设备归属
        ("subscribe_device_notification", "handle_subscribe_device_notification"),
        ("unsubscribe_device_notification", "handle_unsubscribe_device_notification"),
    ]
