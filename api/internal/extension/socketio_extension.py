"""Socket.IO 扩展初始化（ASGI 模式，挂载到 Quart/uvicorn）。

架构（阶段 B：Flask-SocketIO → python-socketio AsyncServer）：

- uvicorn 进程（app.http.asgi_app:app）：
    ``socketio.AsyncServer(async_mode="asgi", client_manager=AsyncRedisManager(REDIS_URL))``
    订阅 Redis 广播频道，负责把事件转发给浏览器客户端（room 映射在服务端维护）。
    注意：``AsyncServer`` **没有** ``message_queue`` 参数（那是 Flask-SocketIO 的写法），
    误传会被 ``**kwargs`` 静默吞掉并退化为单进程广播。
- 任意进程（Celery worker / 同步 service）：
    ``RedisManager(REDIS_URL).emit(...)`` 直接 publish 到 Redis，
    AsyncServer 收到广播后按 room 转发给已连接的客户端。

这样 emit 调用方（同步任务/服务）无需改造，WebSocket 与 HTTP 同驻 uvicorn 事件循环。
"""
import logging
from typing import Any, Mapping, Optional

from socketio import RedisManager


_socketio: Any = None          # AsyncServer（uvicorn 进程内）
_socketio_app: Any = None      # ASGIApp 组合对象（uvicorn 入口）
_redis_manager: Optional[RedisManager] = None


# Capacitor 原生壳的 WebView origin（不可配置，由壳固定）：
# - Android：`https://localhost`（capacitor.config.ts 的 androidScheme='https'）
# - iOS：`capacitor://localhost`
# 这两个 origin 必须放行，否则 App 内所有 HTTP 请求被浏览器按 CORS 拦截，
# 表现是「failed to fetch」而非业务错误（2026-11-29 实测：管理员登录报
# failed to fetch，服务端日志里连请求都没有）。
CAPACITOR_ORIGINS: tuple[str, ...] = (
    "https://localhost",
    "capacitor://localhost",
    "ionic://localhost",
)
# 注意：`null` / `file://`（Electron 打包后的渲染进程 Origin）**刻意不放进
# HTTP CORS** —— 它们也可能来自沙箱 iframe，属于已知的弱 origin；桌面端只在
# Socket.IO 握手层放行（见 resolve_socketio_origins），HTTP 仍走白名单。


def resolve_cors_settings(config: Mapping[str, Any]) -> tuple[list[str], bool]:
    """统一计算 HTTP / Socket.IO 使用的 CORS 配置。"""
    # 归一化：配置可能来自 Config（已切分好的 list）或直接传字符串/元组
    # （测试/脚本）。`list("a,b")` 会拆成单字符，必须先判断类型。
    raw_origins = config.get("CORS_ALLOW_ORIGINS") or []
    if isinstance(raw_origins, str):
        cors_allow_origins = [item.strip() for item in raw_origins.split(",") if item.strip()]
    else:
        cors_allow_origins = [str(item).strip() for item in raw_origins if str(item).strip()]
    cors_supports_credentials = bool(config.get("CORS_SUPPORTS_CREDENTIALS", True))

    if cors_supports_credentials and cors_allow_origins == ["*"]:
        logging.warning("CORS_ALLOW_ORIGINS='*' 与 supports_credentials=True 冲突，已拒绝使用通配符")
        cors_allow_origins = []

    if not cors_allow_origins:
        cors_allow_origins = [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]

    # 原生壳 origin 始终放行：配置漏了它们会让 App 内全部 API 不可用，
    # 而这与业务/凭证无关，属于壳的固定约束。
    for origin in CAPACITOR_ORIGINS:
        if origin not in cors_allow_origins:
            cors_allow_origins.append(origin)

    return cors_allow_origins, cors_supports_credentials


def resolve_socketio_origins(config: Mapping[str, Any]) -> tuple[list[str], bool]:
    """Socket.IO 允许来源：HTTP CORS 白名单 + Electron 的本地 Origin。

    桌面客户端打包后渲染进程是 `file://` 页面，WebSocket 握手 Origin 为
    `"null"`（新版 Chromium）或 `"file://"`（部分版本），都不在 HTTP 白名单里
    → 实时语音/主动提醒等 Socket.IO 全部握手失败（2026-11-19 实测：
    `ws://127.0.0.1/api/socket.io` 直接断开）。
    只对 Socket.IO 放行这两个本地 Origin（HTTP CORS 不变），且连接仍需
    auth token 认证。
    """
    origins, credentials = resolve_cors_settings(config)
    for local_origin in ("null", "file://"):
        if local_origin not in origins:
            origins = [*origins, local_origin]
    return origins, credentials


def get_redis_manager() -> RedisManager:
    """获取跨进程 Redis 广播管理器（任意进程可用，emit 为同步调用）。"""
    global _redis_manager
    if _redis_manager is None:
        from config import Config

        config = Config()
        redis_url = getattr(config, "REDIS_URL", None)
        if not redis_url:
            raise RuntimeError("REDIS_URL 未配置，Socket.IO 跨进程广播不可用")
        _redis_manager = RedisManager(redis_url)
        logging.info("[SocketIO] RedisManager 已初始化（跨进程广播通道）")
    return _redis_manager


def get_socketio() -> Any:
    """获取 AsyncServer 实例（仅 uvicorn 进程内有效）。"""
    return _socketio


def init_socketio_asgi(quart_app: Any, flask_config: Mapping[str, Any]) -> Any:
    """在 uvicorn 进程中初始化 AsyncServer 并挂载到 Quart，返回组合 ASGIApp。

    - ``/socket.io/*`` 路径由 Socket.IO 处理
    - 其余 HTTP 路径透传给 ``quart_app``
    """
    global _socketio, _socketio_app
    if _socketio_app is not None:
        return _socketio_app

    from socketio import AsyncServer, ASGIApp
    from internal.extension.websocket_handlers import register_socketio_handlers
    from internal.extension.realtime_voice_handlers import (
        register_realtime_voice_handlers,
    )
    from internal.extension.device_gateway_handlers import (
        register_device_gateway_handlers,
    )

    cors_origins, cors_credentials = resolve_socketio_origins(flask_config)
    redis_url = flask_config.get("REDIS_URL")

    # python-socketio 的 AsyncServer 没有 message_queue 参数（那是 Flask-SocketIO 的写法），
    # 传进去会被 **kwargs 静默吞掉，结果退化成单进程广播：Celery / 脚本 / 服务端线程
    # 通过 RedisManager 发出的事件没有任何订阅者，前端永远收不到（跨进程推送全断）。
    # 必须显式注入 AsyncRedisManager —— 它在首个客户端连接时 initialize 并订阅 socketio 频道。
    client_manager = None
    if redis_url:
        try:
            from socketio import AsyncRedisManager

            client_manager = AsyncRedisManager(redis_url)
        except Exception:
            logging.warning(
                "[SocketIO] AsyncRedisManager 初始化失败，退化为单进程广播",
                exc_info=True,
            )

    _socketio = AsyncServer(
        async_mode="asgi",
        cors_allowed_origins=cors_origins,
        cors_credentials=cors_credentials,
        logger=False,
        engineio_logger=False,
        client_manager=client_manager,
    )

    register_socketio_handlers(_socketio)
    register_realtime_voice_handlers(_socketio)
    register_device_gateway_handlers(_socketio)

    _socketio_app = ASGIApp(_socketio, other_asgi_app=quart_app)
    logging.info("[SocketIO] AsyncServer 已挂载到 Quart（ASGI 模式）")
    return _socketio_app
