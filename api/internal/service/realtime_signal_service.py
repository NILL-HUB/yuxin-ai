"""统一实时信号发布（前端状态类轮询的唯一唤醒入口）。

背景
----
前端有大量「状态类」轮询（任务胶囊 5s、任务坞 2s、移动端 run 2s、工具确认 5s、
审批 30s……），即使什么都没发生也在周期性打接口。2026-11-22 实测
``GET /assistant-agent/running-tasks`` 单次 8–17ms / 118B，单用户可忽略，但
它是**稳定底噪**：多端（Web + 桌面组件 + 完整面板 + 移动端）叠加、N 个用户
同时在线时，空转请求会随在线数线性增长。

本模块把「状态变化」变成一个推送信号：服务端在状态真正变化的地方
``publish_realtime_signal(account_id, signal)``，前端收到后立即刷新一次，
轮询降级为低频兜底（30–60s）。

约定（新增同类需求必须遵守，禁止再写高频状态轮询）
--------------------------------------------------
- **一个事件名** ``realtime_signal``，payload ``{"signal": "<domain>", "payload": {...}}``；
  新增业务域只加一个 ``SIGNAL_*`` 常量，不新建事件名 / 不新建房间 / 不新建 socket 连接。
- **一个房间** ``realtime:<account_id>``（账号级隔离，与已有通知房间同语义）。
- 发布失败一律降级为日志，绝不影响调用方业务主流程（Redis 抖动不得阻塞任务）。
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

# 前端唯一订阅的事件名（所有业务域共用）
REALTIME_EVENT = "realtime_signal"
REALTIME_ROOM_PREFIX = "realtime:"

# ---- 业务域信号（新增域在此登记，前端按 signal 分发） --------------------
SIGNAL_RUNNING_TASKS = "running_tasks"  # 对话任务出现/开始/结束（胶囊、任务坞、移动端）
SIGNAL_CONVERSATIONS = "conversations"  # 会话列表发生变化（新建/重命名/首轮回答入库）
SIGNAL_APPROVALS = "approvals"  # 审批待办数量变化
SIGNAL_TOOL_CONFIRMATION = "tool_confirmation"  # 工具待确认出现/被处理
SIGNAL_CHAT_QUEUE = "chat_queue"  # 对话消息队列变化
SIGNAL_BACKGROUND_TASKS = "background_tasks"  # 后台任务进度/终态
SIGNAL_SUBAGENTS = "subagents"  # 主代理派发的子代理状态变化（名册/卡片）
# 会话级通知（2026-11-22 并入统一通道：原 5 条独立 Socket.IO 连接收敛为 1 条）
SIGNAL_DOCUMENT_INDEX = "document_index_notification"  # 文档索引/渲染/视频编辑结果
SIGNAL_AGENT_NOTIFICATION = "agent_notification"  # Agent 构建完成
SIGNAL_ARTIFACT_READY = "artifact_ready"  # 异步成品就绪回填
SIGNAL_PROACTIVE_FEED = "proactive_feed_notification"  # 小钰主动动态
# 设备通道（device:<id>）仍独立：按设备而非账号隔离，且需设备归属校验。


def realtime_room(account_id: UUID | str) -> str:
    """账号实时房间：同一账号的多端（Web/桌面/移动）共用一个房间。"""
    return f"{REALTIME_ROOM_PREFIX}{account_id}"


def publish_realtime_signal(
    account_id: UUID | str | None,
    signal: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """向账号实时房间推送一个信号。

    - 同步方法，可在 Celery worker / API 进程 / service 任意位置调用；
    - 走 ``RedisManager.emit`` → Redis pub/sub → uvicorn 内 AsyncServer 转发，
      因此跨进程可用；
    - 无连接、Redis 不可用、序列化失败均只记日志，不抛出。
    """
    account_id = str(account_id or "").strip()
    signal = str(signal or "").strip()
    if not account_id or not signal:
        return
    try:
        from internal.extension.socketio_extension import get_redis_manager

        manager = get_redis_manager()
        manager.emit(
            REALTIME_EVENT,
            {"signal": signal, "payload": dict(payload or {})},
            room=realtime_room(account_id),
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "实时信号发布失败 signal=%s account=%s: %s", signal, account_id, exc
        )
