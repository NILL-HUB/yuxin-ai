"""ASGI 全量 HTTP 入口（阶段 3 完成态）。

由 uvicorn 承载全部 HTTP 与 Socket.IO，用于承载高并发 Agent 流式对话
（方案 B：async 全链路，单事件循环内执行）。

架构要点：
- 复用 app.http.app 的 Http 容器作为依赖容器（config / extensions / injector）
- 核心消费链路：AppRuntimeService.stream_agent_events_async
  -> agent.astream（LangGraph async 图 + async LLM 节点），全程不占用子线程
- 同步 DB/模型解析调用通过 asyncio.to_thread 移入线程池，避免阻塞事件循环

端点：
- POST /api/async/chat/completion
    请求体 JSON:
      app_id: UUID                  应用 ID
      account_id: UUID              账户 ID（应用归属人）
      query: str                    用户提问
      image_urls: list[str]         图片 URL 列表（可选）
      history: list                 历史消息（可选）
      long_term_memory: str         长期记忆摘要（可选）
      conversation_id: str          会话 ID（可选）
      message_id: str               消息 ID（可选）
      reasoning_effort: str         推理强度 none|low|medium|high|max（可选，默认 medium）
    响应: text/event-stream（SSE 事件流）
"""

import json
import logging
from dataclasses import asdict
from types import SimpleNamespace

from quart import Quart, Response, request
from werkzeug.exceptions import HTTPException, MethodNotAllowed, NotFound

from app.http.app import app as flask_app
from internal.exception import CustomException
from internal.extension.socketio_extension import resolve_cors_settings
from internal.service.agent_undo_service import InvalidParamException

logger = logging.getLogger(__name__)

quart_app = Quart(__name__, static_folder=None)
# 请求体上限（2026-11-22）：Quart 0.20 默认 MAX_CONTENT_LENGTH = 16MB，视频素材
# （1080p/30s 常见 30–90MB）上传直接被 413 拒绝，且响应头是 uvicorn/Quart 的 413
# 页面——排查时极易误判为 nginx 限制（实测两层 nginx 都已放到 200M 仍失败）。
# 这里与 cos_service.MAX_UPLOAD_FILE_BYTES（200MB）对齐；更大的文件走分片上传。
quart_app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
# 表单非文件字段内存上限保持宽松（默认 500KB 对多字段表单偏紧，与文件大小无关）
quart_app.config.setdefault("MAX_FORM_MEMORY_SIZE", 8 * 1024 * 1024)


@quart_app.before_serving
async def _configure_asgi_executor() -> None:
    """放大 asyncio 默认线程池（长任务不饿死普通请求）。

    SSE 长任务（审批等待、深链路、沙箱/浏览器执行）的「单帧」会长时间占用一个
    ``asyncio.to_thread`` 线程（``support._sse_response`` 每帧一个 to_thread 任务，
    单帧上限 ``SSE_MAX_FRAME_SECONDS``）。默认池只有 ``min(32, cpu+4)``（本机 8 核 = 12），
    多任务并发时普通请求会在池里排队。这里显式放大到 24：**低于 DB 连接池
    （SQLALCHEMY_POOL_SIZE=30）**，避免「线程数超过连接数」造成的必然等待。
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=24, thread_name_prefix="asgi-worker")
    )

quart_app.config.from_mapping(flask_app.config)

# 阶段 2.3：将 Quart 请求的同步字段注入请求作用域（internal.context.request / g /
# has_request_context）。Quart request 为 async 对象，同步 service / to_thread 线程中
# 无法直接访问，故在请求入口快照 headers/remote_addr/method/args 等字段。
# 注意：普通 threading.Thread 不继承 contextvars，后台任务天然不感知请求数据。
from internal.context import clear_request_scope, set_request_scope


@quart_app.before_request
async def _bind_request_scope():
    request_scope = SimpleNamespace(
        headers=dict(request.headers),
        remote_addr=request.remote_addr or "",
        method=request.method or "",
        args=dict(request.args),
        json=None,
        files={},
        form={},
        cookies=dict(request.cookies),
    )
    set_request_scope(request_scope)


_ROUTE_MATCHED = "matched"
_ROUTE_NOT_FOUND = "not_found"
_ROUTE_METHOD_NOT_ALLOWED = "method_not_allowed"


def _route_match_status(path: str, method: str) -> str:
    """判断请求路径是否命中已注册路由（全站唯一判定入口）。

    供管理端 RBAC 门禁在鉴权前区分「路径不存在」与「无权限」：
    - NotFound → not_found（404）
    - MethodNotAllowed → method_not_allowed（405）
    - 其余命中（含自动 OPTIONS/HEAD、带参数路由、重定向规则）→ matched

    直接使用 Quart url_map 的匹配能力，不自行解析路径，避免各处各写一套；
    带参数路由（如 `/admin/admin-users/<uuid:admin_id>`）同样按真实规则匹配。
    """
    adapter = quart_app.url_map.bind("localhost")
    try:
        adapter.match(path, method=str(method or "GET").upper())
    except MethodNotAllowed:
        return _ROUTE_METHOD_NOT_ALLOWED
    except NotFound:
        return _ROUTE_NOT_FOUND
    except HTTPException:
        # 其它框架级路由异常（如尾斜杠重定向）说明路径本身存在。
        return _ROUTE_MATCHED
    return _ROUTE_MATCHED


@quart_app.before_request
async def _enforce_admin_rbac():
    """全局管理端 RBAC 门禁：所有 /admin/* 先判路由，再认证与权限映射。

    顺序：未注册路径 → 404、方法不支持 → 405，之后才进入认证；否则
    fail-closed 会把「路径写错」也报成 403，调用方无法区分 404 与无权限。
    """
    path = request.path or ""
    if not path.startswith("/admin/"):
        return None
    match_status = _route_match_status(path, request.method or "GET")
    if match_status == _ROUTE_NOT_FOUND:
        return _support._err("not_found", "接口不存在", 404)
    if match_status == _ROUTE_METHOD_NOT_ALLOWED:
        return _support._err("method_not_allowed", "请求方法不被允许", 405)
    if path in _support._ADMIN_PUBLIC_PATHS:
        return None
    if path in _support._ADMIN_AUTH_ONLY_PATHS:
        _, err = await _support._resolve_admin_permission(None)
        return err
    permission = _support._admin_route_permission(request.method or "GET", path)
    if not permission:
        return _support._err("forbidden", "无权限访问该管理接口", 403)
    _, err = await _support._resolve_admin_permission(permission)
    return err


@quart_app.before_request
async def _require_json_object_body():
    """application/json 请求体必须是 JSON 对象（全局守卫，避免各路由打补丁）。

    - 仅处理 Content-Type 为 application/json 的请求；multipart/form-data、
      非 JSON 原始 body（get_data 会命中缓存）与 SSE 请求链路不受影响。
    - 解析失败不在此拦截（交给既有 UnicodeDecodeError / BadRequest 处理）。
    - 解析成功但不是 dict（字符串 / 数组 / null）→ 400 validate_error，
      避免路由内 `payload.get(...)` 抛 AttributeError 变成 500。
    - 兼容：GET/HEAD/OPTIONS/DELETE 的**字面 null** 视为"无请求体"（部分客户端
      与测试工具用 json=None 表达空 body）；写方法 POST/PUT/PATCH 的 null 仍拒绝。
    - `/a2a` 精确豁免：JSON-RPC 2.0 的请求体允许数组/字符串/null，错误响应必须是
      裸 JSON-RPC（-32600/-32700），由 a2a_routes 自行解析并返回，不能套业务信封。
    """
    if request.path == "/a2a":
        return None
    if not request.is_json:
        return None
    raw = await request.get_data()
    if not raw or not raw.strip():
        # 空 body 保持既有容错（路由普遍按 `or {}` 处理），不算非法参数。
        return None
    payload = await request.get_json()
    if payload is None and (request.method or "").upper() in {"GET", "HEAD", "OPTIONS", "DELETE"}:
        return None
    if not isinstance(payload, dict):
        return _support._err("validate_error", "请求体必须是 JSON 对象", 400)
    return None


@quart_app.teardown_request
async def _clear_request_scope(*_args):
    clear_request_scope()
    # 兜底清理主线程（async 事件循环线程）可能开启的同步 db.session：
    # 若某 async 路由直接使用 db.session 读库后未显式 commit/rollback，
    # 这里 remove() 会结束残留事务并归还连接，避免 idle in transaction 累积。
    # 注：to_thread 线程池内的 session 由 support._to_thread 的 finally remove 负责。
    try:
        from internal.extension.database_extension import db

        remove_session = getattr(db.session, "remove", None)
        if callable(remove_session):
            remove_session()
    except Exception:
        pass


@quart_app.errorhandler(CustomException)
async def _handle_custom_exception(error: CustomException) -> Response:
    response, _status = flask_app._register_error_handler(error)
    return response


@quart_app.errorhandler(InvalidParamException)
async def _handle_invalid_param(error: InvalidParamException) -> Response:
    """参数非法（如 ID 不是 UUID）：HTTP 400 + code=invalid_param。

    业务异常默认固定 HTTP 200（前端按业务码判定）；该异常显式表示
    "请求参数本身不合法"，因此走独立 handler 返回真实 400，避免 500。
    """
    return _support._err("invalid_param", error.message, 400)


@quart_app.errorhandler(413)
async def _handle_payload_too_large(error):  # noqa: ANN001
    """请求体过大统一返回 JSON：默认 HTML 页会让前端提示「后端服务可能未更新」。"""
    from internal.entity.upload_file_entity import MAX_IMAGE_UPLOAD_MB

    return (
        json.dumps(
            {
                "code": "payload_too_large",
                "message": f"上传内容过大（图片上限 {MAX_IMAGE_UPLOAD_MB}MB，其它文件 200MB）",
                "data": None,
            },
            ensure_ascii=False,
        ),
        413,
        {"Content-Type": "application/json"},
    )


@quart_app.errorhandler(404)
async def _handle_http_not_found(_error) -> Response:
    """框架级 404（未匹配任何路由）统一 JSON，不再返回 HTML。"""
    return _support._err("not_found", "接口不存在", 404)


@quart_app.errorhandler(405)
async def _handle_http_method_not_allowed(_error) -> Response:
    """框架级 405（路径存在但方法不支持）统一 JSON，HTTP 状态保留 405。"""
    return _support._err("method_not_allowed", "请求方法不被允许", 405)


@quart_app.errorhandler(UnicodeDecodeError)
async def _handle_unicode_decode_error(_error: UnicodeDecodeError) -> Response:
    """请求体编码非法（残缺字节 / 非 UTF-8 客户端）返回 400，而非 500。

    客户端编码问题不应记为服务端错误：此前会以 500 + 整段堆栈进日志，
    既误导排障，也让调用方误以为服务故障。
    """
    logger.warning("请求体编码非法（需 UTF-8）: %s %s", request.method, request.path)
    return _support._err(
        "invalid_encoding",
        "请求体编码非法，请使用 UTF-8 编码提交（含中文时请显式 UTF-8）",
        400,
    )


@quart_app.after_request
async def _add_cors_headers(response: Response) -> Response:
    origins, supports_credentials = resolve_cors_settings(quart_app.config)
    origin = request.headers.get("Origin") or ""
    if origin in origins:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Credentials"] = (
        "true" if supports_credentials else "false"
    )
    # 允许头必须覆盖前端所有实际发送的自定义头：
    # - X-Device-Id：桌面/手机客户端注册设备后**每个请求**都会带（request.ts），
    #   漏了它会让 App 内全部请求预检失败（表现「登录后 API 全挂」，2026-11-29 实测）。
    # - X-Account-Id / X-Client-Type：访客与多端标识。
    # 这里用白名单拼装而非回显请求头，避免把任意头透传给下游。
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, Authorization, X-Account-Id, X-Client-Type, X-Device-Id"
    )
    response.headers["Access-Control-Allow-Methods"] = (
        "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    )
    return response

# 阶段 3.3：初始化异步数据库会话基建（惰性创建引擎，供原生 async 端点使用）
# 说明：async_db（database_extension.db）已由 app.http.app 容器初始化（Http.__init__
# 调用 db.init_app(conf)）。此处不再重复 init，避免覆盖容器配置。

# 公共 helper 已迁移至 app.http.support。为避免 re-export 一次性绑定导致
# 测试 monkeypatch（monkeypatch.setattr(support, ...)）无法通过 asgi_app
# 模块属性（admin_routes_*/user_routes_9 的 ``a._ok(...)`` 等）生效，
# 此处以薄转发函数转发到 support：调用时实时解析 support 模块属性。
from app.http import support as _support


def _get_services():
    return _support._get_services()


def _load_runtime_context(app_id, account_id, image_urls):
    return _support._load_runtime_context(app_id, account_id, image_urls)


def _load_account(account_id):
    return _support._load_account(account_id)


def _get_conversation_service():
    return _support._get_conversation_service()


def _get_service(cls):
    return _support._get_service(cls)


def _json_resp(data=None, code="success", message="", status=200):
    return _support._json_resp(data, code=code, message=message, status=status)


def _ok(data=None):
    return _support._ok(data)


def _ok_msg(message):
    return _support._ok_msg(message)


def _err(code, message, status=400):
    return _support._err(code, message, status=status)


def _is_sync_iterator(obj):
    return _support._is_sync_iterator(obj)


def _sse_response(generator):
    return _support._sse_response(generator)


async def _resolve_account(account_id_override: str | None = None):
    return await _support._resolve_account(account_id_override)


async def _resolve_admin_ai_account():
    """管理端 AI 辅助端点的调用身份（管理员 token，成本由系统承担，不回落到用户账号）。"""
    return await _support._resolve_admin_ai_account()


async def _resolve_admin_permission(permission_code: str):
    return await _support._resolve_admin_permission(permission_code)


async def _resolve_admin_operator():
    return await _support._resolve_admin_operator()


async def _resolve_admin_account():
    return await _support._resolve_admin_account()


def _field(raw, default=None):
    return _support._field(raw, default)


def _int_arg(name, default):
    return _support._int_arg(name, default)


def _to_thread(fn, *args, **kwargs):
    return _support._to_thread(fn, *args, **kwargs)


def _resolve_webapp_actor():
    return _support._resolve_webapp_actor()


_service_cache = _support._service_cache


from app.http.admin_routes_1 import register_routes as _register_admin_routes_1
from app.http.admin_routes_2 import register_routes as _register_admin_routes_2
from app.http.admin_routes_3 import register_routes as _register_admin_routes_3
from app.http.admin_routes_4 import register_routes as _register_admin_routes_4
from app.http.admin_routes_5 import register_routes as _register_admin_routes_5
from app.http.admin_routes_6 import register_routes as _register_admin_routes_6
from app.http.admin_routes_7 import register_routes as _register_admin_routes_7
from app.http.admin_routes_8 import register_routes as _register_admin_routes_8
from app.http.admin_workspace_routes import register_routes as _register_admin_workspace_routes
from app.http.admin_tool_market_routes import register_routes as _register_admin_tool_market_routes
from app.http.admin_agent_host_routes import register_routes as _register_admin_agent_host_routes
from app.http.web_push_routes import register_routes as _register_web_push_routes
from app.http.user_routes_9 import register_routes as _register_user_routes_9

from app.http.account_auth_routes import register_routes as _register_account_auth_routes
from app.http.commerce_routes import register_routes as _register_commerce_routes
from app.http.admin_commerce_routes import register_routes as _register_admin_commerce_routes
from app.http.apps_routes import register_routes as _register_apps_routes
from app.http.persona_routes import register_routes as _register_persona_routes
from app.http.chat_routes import register_routes as _register_chat_routes
from app.http.conversation_routes import register_routes as _register_conversation_routes
from app.http.task_lifecycle_routes import register_routes as _register_task_lifecycle_routes
from app.http.home_misc_routes import register_routes as _register_home_misc_routes
from app.http.knowledge_mcp_routes import register_routes as _register_knowledge_mcp_routes
from app.http.schedule_assistant_routes import register_routes as _register_schedule_assistant_routes
from app.http.skills_tools_routes import register_routes as _register_skills_tools_routes
from app.http.a2a_routes import register_routes as _register_a2a_routes
from app.http.desktop_routes import register_routes as _register_desktop_routes
from app.http.im_voice_routes import register_routes as _register_im_voice_routes
from app.http.user_recycle_bin_routes import register_routes as _register_user_recycle_bin_routes
from app.http.browser_session_routes import register_routes as _register_browser_session_routes
from app.http.chunked_upload_routes import register_routes as _register_chunked_upload_routes
from app.http.file_center_routes import register_routes as _register_file_center_routes
from app.http.push_routes import register_routes as _register_push_routes
from app.http.sms_callback_routes import register_routes as _register_sms_callback_routes
from app.http.platform_session_routes import register_routes as _register_platform_session_routes
from app.http.video_draft_routes import register_routes as _register_video_draft_routes
from app.http.work_item_routes import register_routes as _register_work_item_routes
from app.http.document_poster_routes import register_routes as _register_document_poster_routes
from app.http.openapi_routes import register_routes as _register_openapi_routes

_register_admin_routes_1(quart_app)
_register_admin_routes_2(quart_app)
_register_admin_routes_3(quart_app)
_register_admin_routes_4(quart_app)
_register_admin_routes_5(quart_app)
_register_admin_routes_6(quart_app)
_register_admin_routes_7(quart_app)
_register_admin_routes_8(quart_app)
_register_admin_workspace_routes(quart_app)
_register_admin_tool_market_routes(quart_app)
_register_admin_agent_host_routes(quart_app)
_register_web_push_routes(quart_app)
_register_user_routes_9(quart_app)

_register_chat_routes(quart_app)
_register_conversation_routes(quart_app)
_register_task_lifecycle_routes(quart_app)
_register_account_auth_routes(quart_app)
_register_commerce_routes(quart_app)
_register_admin_commerce_routes(quart_app)
_register_home_misc_routes(quart_app)
_register_apps_routes(quart_app)
_register_persona_routes(quart_app)
_register_skills_tools_routes(quart_app)
_register_knowledge_mcp_routes(quart_app)
_register_schedule_assistant_routes(quart_app)
_register_a2a_routes(quart_app)
_register_desktop_routes(quart_app)
_register_im_voice_routes(quart_app)
_register_user_recycle_bin_routes(quart_app)
_register_browser_session_routes(quart_app)
_register_chunked_upload_routes(quart_app)
_register_file_center_routes(quart_app)
_register_push_routes(quart_app)
_register_sms_callback_routes(quart_app)
_register_platform_session_routes(quart_app)
_register_video_draft_routes(quart_app)
_register_work_item_routes(quart_app)
_register_document_poster_routes(quart_app)
_register_openapi_routes(quart_app)


# Socket.IO（ASGI 模式）：/socket.io/* 由 AsyncServer 处理，其余 HTTP 透传 quart_app。
# uvicorn 入口：app.http.asgi_app:app
from internal.extension.socketio_extension import init_socketio_asgi

app = init_socketio_asgi(quart_app, flask_app.config)
