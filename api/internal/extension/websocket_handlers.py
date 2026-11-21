"""WebSocket 事件处理（ASGI 模式，python-socketio AsyncServer）"""
import logging
from typing import Any
from uuid import UUID

from internal.exception import UnauthorizedException
from internal.lib.websocket_manager import ws_manager
from internal.service import AccountService, JwtService


def _resolve_socket_account_id(auth: dict[str, Any] | None = None) -> UUID:
    """根据握手认证信息解析并校验当前 Socket 对应的账号。"""
    payload = auth or {}
    token = str(payload.get("token", "")).strip()
    if not token:
        raise UnauthorizedException("Socket 连接缺少访问令牌")

    from app.http.module import injector

    jwt_service = injector.get(JwtService)
    account_service = injector.get(AccountService)

    token_payload = jwt_service.parse_token(token)
    account_service.validate_access_session(token_payload)

    account_id_raw = str(token_payload.get("sub", "")).strip()
    if not account_id_raw:
        raise UnauthorizedException("访问令牌缺少账号标识")

    try:
        account_id = UUID(account_id_raw)
    except ValueError as exc:
        raise UnauthorizedException("访问令牌中的账号标识非法") from exc

    account = account_service.get_account(account_id)
    if not account:
        raise UnauthorizedException("账号不存在或已失效")

    return account.id


def _require_authenticated_connection(sid: str):
    """确保当前 Socket 已通过握手鉴权并绑定账号。"""
    connection = ws_manager.get_connection(sid)
    if not connection:
        raise UnauthorizedException("Socket 连接未完成认证")

    return connection


async def handle_connect(sid: str, environ: dict[str, Any] | None = None, auth: dict[str, Any] | None = None) -> bool | None:
    """建立连接时校验握手 token，并绑定 Socket -> 账号映射。"""
    try:
        account_id = _resolve_socket_account_id(auth)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected sid=%s: %s", sid, exc)
        return False

    ws_manager.add_connection(sid, account_id)
    return None


async def handle_disconnect(sid: str) -> None:
    """断开连接时清理连接记录。"""
    ws_manager.remove_connection(sid)


async def handle_subscribe_message(sid: str, data: dict[str, Any] | None = None) -> None:
    """订阅消息流更新。"""
    try:
        _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected subscribe_message sid=%s: %s", sid, exc)
        return

    payload = data or {}
    message_id = str(payload.get("message_id", "")).strip()
    conversation_id = str(payload.get("conversation_id", "")).strip()
    if not message_id:
        return

    ws_manager.subscribe_message(sid, message_id, conversation_id)


async def handle_unsubscribe_message(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅消息流更新。"""
    try:
        _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected unsubscribe_message sid=%s: %s", sid, exc)
        return

    payload = data or {}
    message_id = str(payload.get("message_id", "")).strip()
    if not message_id:
        return

    ws_manager.unsubscribe_message(sid, message_id)


async def handle_subscribe_document_index_notification(sid: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """订阅文档索引完成通知。"""
    from internal.extension.socketio_extension import get_socketio

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected document subscribe sid=%s: %s", sid, exc)
        return {"ok": False, "error": "unauthorized"}

    user_channel = str(connection.account_id)
    ws_manager.subscribe_notification(sid, user_channel)
    sio = get_socketio()
    if sio is not None:
        await sio.enter_room(sid, user_channel)
    return {"ok": True, "channel": user_channel}


async def handle_unsubscribe_document_index_notification(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅文档索引完成通知。"""
    from internal.extension.socketio_extension import get_socketio

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected document unsubscribe sid=%s: %s", sid, exc)
        return

    ws_manager.unsubscribe_notification(sid, str(connection.account_id))
    sio = get_socketio()
    if sio is not None:
        await sio.leave_room(sid, str(connection.account_id))


async def handle_subscribe_agent_notification(sid: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """订阅Agent构建完成通知。"""
    from internal.extension.socketio_extension import get_socketio

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected agent subscribe sid=%s: %s", sid, exc)
        return {"ok": False, "error": "unauthorized"}

    # 使用前缀区分Agent通知
    agent_notification_key = f"agent:{connection.account_id}"
    ws_manager.subscribe_notification(sid, agent_notification_key)
    sio = get_socketio()
    if sio is not None:
        await sio.enter_room(sid, agent_notification_key)
    return {"ok": True, "channel": agent_notification_key}


async def handle_unsubscribe_agent_notification(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅Agent构建完成通知。"""
    from internal.extension.socketio_extension import get_socketio

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected agent unsubscribe sid=%s: %s", sid, exc)
        return

    # 使用前缀区分Agent通知
    agent_notification_key = f"agent:{connection.account_id}"
    ws_manager.unsubscribe_notification(sid, agent_notification_key)
    sio = get_socketio()
    if sio is not None:
        await sio.leave_room(sid, agent_notification_key)


async def handle_subscribe_artifact_notification(sid: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """订阅「成品就绪」回填通知（对话内成片预览）。

    房间仍按账号隔离（与文档索引通知同一 room 语义），只是事件名独立——
    前端据此把播放器插入原消息，而不是像文档通知那样弹 toast。
    """
    from internal.extension.socketio_extension import get_socketio

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected artifact subscribe sid=%s: %s", sid, exc)
        return {"ok": False, "error": "unauthorized"}

    artifact_channel = f"artifact:{connection.account_id}"
    ws_manager.subscribe_notification(sid, artifact_channel)
    sio = get_socketio()
    if sio is not None:
        await sio.enter_room(sid, artifact_channel)
    return {"ok": True, "channel": artifact_channel}


async def handle_unsubscribe_artifact_notification(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅「成品就绪」回填通知。"""
    from internal.extension.socketio_extension import get_socketio

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected artifact unsubscribe sid=%s: %s", sid, exc)
        return

    artifact_channel = f"artifact:{connection.account_id}"
    ws_manager.unsubscribe_notification(sid, artifact_channel)
    sio = get_socketio()
    if sio is not None:
        await sio.leave_room(sid, artifact_channel)


async def handle_subscribe_device_notification(sid: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """订阅设备定向通知（房间 device:<device_id>，订阅前校验设备归属）。

    手机端进入某台设备后订阅该房间，接收设备状态变更与设备侧任务回执；
    非本人设备一律拒绝（防越权订阅）。
    """
    from internal.extension.socketio_extension import get_socketio
    from internal.lib.websocket_manager import device_room_key

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected device subscribe sid=%s: %s", sid, exc)
        return {"ok": False, "error": "unauthorized"}

    device_id = str((data or {}).get("device_id", "")).strip()
    if not device_id:
        return {"ok": False, "error": "device_id_required"}

    bindable = False
    try:
        from app.http.module import injector
        from internal.extension.database_extension import db
        from internal.service.desktop_device_service import DesktopDeviceService

        bindable = DesktopDeviceService(db=db).device_bindable(connection.account_id, device_id)
    except Exception:
        logging.warning("[WS] device subscribe ownership check failed sid=%s device=%s", sid, device_id, exc_info=True)
    if not bindable:
        return {"ok": False, "error": "device_not_found"}

    channel = device_room_key(device_id)
    ws_manager.subscribe_notification(sid, channel)
    sio = get_socketio()
    if sio is not None:
        await sio.enter_room(sid, channel)
    return {"ok": True, "channel": channel}


async def handle_unsubscribe_device_notification(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅设备定向通知。"""
    from internal.extension.socketio_extension import get_socketio
    from internal.lib.websocket_manager import device_room_key

    try:
        _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected device unsubscribe sid=%s: %s", sid, exc)
        return

    device_id = str((data or {}).get("device_id", "")).strip()
    if not device_id:
        return

    channel = device_room_key(device_id)
    ws_manager.unsubscribe_notification(sid, channel)
    sio = get_socketio()
    if sio is not None:
        await sio.leave_room(sid, channel)


async def handle_subscribe_proactive_feed_notification(sid: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """订阅「小钰动态」实时提醒（房间 proactive:<account_id>）。

    与动态流落库解耦：L2 及以上等级的事件会向该房间推送
    ``proactive_feed_notification``；前端只负责刷新列表与提示，
    未订阅（或离线）时依旧能在动态列表里看到记录，不会丢消息。
    """
    from internal.extension.socketio_extension import get_socketio
    from internal.service.proactive_delivery_service import proactive_feed_room

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected proactive feed subscribe sid=%s: %s", sid, exc)
        return {"ok": False, "error": "unauthorized"}

    channel = proactive_feed_room(connection.account_id)
    ws_manager.subscribe_notification(sid, channel)
    sio = get_socketio()
    if sio is not None:
        await sio.enter_room(sid, channel)
    return {"ok": True, "channel": channel}


async def handle_unsubscribe_proactive_feed_notification(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅「小钰动态」实时提醒。"""
    from internal.extension.socketio_extension import get_socketio
    from internal.service.proactive_delivery_service import proactive_feed_room

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected proactive feed unsubscribe sid=%s: %s", sid, exc)
        return

    channel = proactive_feed_room(connection.account_id)
    ws_manager.unsubscribe_notification(sid, channel)
    sio = get_socketio()
    if sio is not None:
        await sio.leave_room(sid, channel)


async def handle_subscribe_realtime(sid: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """订阅账号实时信号（前端状态类轮询的唯一唤醒通道）。

    一个房间 ``realtime:<account_id>``、一个事件 ``realtime_signal``，payload 的
    ``signal`` 字段区分业务域（running_tasks / approvals / chat_queue ...）。
    新增业务域只加 signal 常量，不新建事件名与房间——避免每类状态各建一套推送。
    """
    from internal.extension.socketio_extension import get_socketio
    from internal.service.realtime_signal_service import realtime_room

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected realtime subscribe sid=%s: %s", sid, exc)
        return {"ok": False, "error": "unauthorized"}

    rt_channel = realtime_room(connection.account_id)
    ws_manager.subscribe_notification(sid, rt_channel)
    sio = get_socketio()
    if sio is not None:
        await sio.enter_room(sid, rt_channel)
    return {"ok": True, "channel": rt_channel}


async def handle_unsubscribe_realtime(sid: str, data: dict[str, Any] | None = None) -> None:
    """取消订阅账号实时信号。"""
    from internal.extension.socketio_extension import get_socketio
    from internal.service.realtime_signal_service import realtime_room

    try:
        connection = _require_authenticated_connection(sid)
    except UnauthorizedException as exc:
        logging.warning("[WS] rejected realtime unsubscribe sid=%s: %s", sid, exc)
        return

    rt_channel = realtime_room(connection.account_id)
    ws_manager.unsubscribe_notification(sid, rt_channel)
    sio = get_socketio()
    if sio is not None:
        await sio.leave_room(sid, rt_channel)


def register_socketio_handlers(socketio: Any) -> None:
    """在 Socket.IO 初始化完成后显式注册事件处理器（on 装饰器形式）。"""
    socketio.on("connect")(handle_connect)
    socketio.on("disconnect")(handle_disconnect)
    socketio.on("subscribe_message")(handle_subscribe_message)
    socketio.on("unsubscribe_message")(handle_unsubscribe_message)
    socketio.on("subscribe_document_index_notification")(handle_subscribe_document_index_notification)
    socketio.on("unsubscribe_document_index_notification")(handle_unsubscribe_document_index_notification)
    socketio.on("subscribe_agent_notification")(handle_subscribe_agent_notification)
    socketio.on("unsubscribe_agent_notification")(handle_unsubscribe_agent_notification)
    socketio.on("subscribe_artifact_notification")(handle_subscribe_artifact_notification)
    socketio.on("unsubscribe_artifact_notification")(handle_unsubscribe_artifact_notification)
    socketio.on("subscribe_realtime")(handle_subscribe_realtime)
    socketio.on("unsubscribe_realtime")(handle_unsubscribe_realtime)
    socketio.on("subscribe_device_notification")(handle_subscribe_device_notification)
    socketio.on("unsubscribe_device_notification")(handle_unsubscribe_device_notification)
    socketio.on("subscribe_proactive_feed_notification")(handle_subscribe_proactive_feed_notification)
    socketio.on("unsubscribe_proactive_feed_notification")(handle_unsubscribe_proactive_feed_notification)
