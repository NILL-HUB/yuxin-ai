"""app.http 公共支撑模块：Quart 路由复用的 helper 集中地（从 asgi_app.py 拆出）。

职责：
- 统一响应出口（_json_resp / _ok / _ok_msg / _err）
- 鉴权（_resolve_account）与账号加载（_load_account / _load_runtime_context）
- 桥接（_to_thread：同步 service 移入线程池 + 运行时容器上下文）
- SSE 流式（_sse_response：同步生成器 → async SSE，含心跳与活性超时）
- 表单校验辅助（_field / _int_arg）
- service 获取（_get_service / _get_services / _get_conversation_service，集中缓存）
"""

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from uuid import UUID

from quart import Response, request

from app.http.app import app as flask_app  # noqa: F401  兼容外部按模块属性引用
from app.http.module import injector
from internal.service.account_service import AccountService
from internal.service.app_runtime_service import AppRuntimeService
from internal.service.app_service import AppService
from internal.service.language_model_service import LanguageModelService

logger = logging.getLogger(__name__)

_services = None
_conversation_service = None
_service_cache = {}


def _get_services():
    """惰性获取运行时服务单例。

    延迟到首次请求时再通过 injector 实例化，避免模块导入阶段
    构建整棵依赖树（测试环境可替换本函数以注入替身）。
    """
    global _services
    if _services is None:
        _services = (
            injector.get(AppRuntimeService),
            injector.get(LanguageModelService),
            injector.get(AccountService),
            injector.get(AppService),
        )
    return _services


def _load_runtime_context(app_id, account_id, image_urls):
    """在运行时容器上下文中加载 account / draft_app_config / async llm。

    同步 DB 操作集中在线程中执行（配合 asyncio.to_thread 调用），
    避免阻塞 uvicorn 事件循环。内部走 app_session_scope：本函数可能被裸
    `asyncio.to_thread` 直接调用（见 chat_routes），线程退出必须归还 session。
    """
    from internal.lib.runtime_context import app_session_scope

    _services = _get_services()
    language_model_service, account_service, app_service = _services[1], _services[2], _services[3]
    with app_session_scope():
        account = account_service.get_account(account_id)
        draft_app_config = app_service.get_draft_app_config(app_id, account)
        resolution = language_model_service.resolve_runtime_language_model(
            draft_app_config.get("model_config") or {},
            image_urls=image_urls,
            entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
            use_async_class=True,
        )
        return account, draft_app_config, resolution.llm


def _load_account(account_id):
    """在线程中加载 account（同步 DB 访问，配合 asyncio.to_thread 调用）。

    内部走 app_session_scope：本函数可能被裸 `asyncio.to_thread` 直接调用
    （见 `_resolve_account`），线程退出必须归还 session。
    """
    from internal.lib.runtime_context import app_session_scope

    _services = _get_services()
    account_service = _services[2]
    with app_session_scope():
        return account_service.get_account(account_id)


def _get_conversation_service():
    """惰性获取 ConversationService 单例（测试可替换）。"""
    global _conversation_service
    if _conversation_service is None:
        from internal.service.conversation_service import ConversationService

        _conversation_service = injector.get(ConversationService)
    return _conversation_service


def _get_service(cls):
    """按类型惰性获取 injector 服务单例（测试可替换 _service_cache）。"""
    if cls not in _service_cache:
        _service_cache[cls] = injector.get(cls)
    return _service_cache[cls]


def _json_resp(data=None, code="success", message="", status=200):
    """统一 JSON 响应（与 Flask 侧 HttpCode 契约一致：业务码为字符串）。

    成功业务码使用 HttpCode.SUCCESS 的字符串值 "success"（与前端 isApiResponse
    的 typeof code === 'string' 校验匹配）；status 为 HTTP 状态码（数字）。
    """
    return Response(
        json.dumps({"code": code, "message": message, "data": data}, ensure_ascii=False, default=str),
        mimetype="application/json",
        status=status,
    )


def _ok(data=None):
    return _json_resp(data)


def _ok_msg(message):
    return _json_resp(None, message=message)


def _err(code, message, status=400):
    return _json_resp(None, code=code, message=message, status=status)


def _is_sync_iterator(obj):
    """判断返回值是否为同步生成器/迭代器（用于 SSE 流式响应）。"""
    return not isinstance(obj, (dict, list, str, int, float, bool, type(None))) and hasattr(
        obj, "__next__"
    )


SSE_HEARTBEAT_INTERVAL = 15.0  # 单帧静默超过该时长输出心跳注释帧，维持连接活性
# 单帧(单次 next)可执行的最长时间。Agent 图内单节点（如 deep_agent 内部长 LLM 调用/
# 深度思考）可能持续数十秒~分钟级，期间只发 keep-alive；超过该上限仍无实质事件产出，
# 判定生成器线程异常卡死（非慢执行），终止流避免永久挂起。
SSE_MAX_FRAME_SECONDS = 1800.0


def _sse_response(generator):
    """把同步生成器转成 async SSE 响应流。

    生成器在 to_thread 线程 + 运行时容器上下文中逐步迭代，
    保证内部对 current_app / DB session 的访问可用，且不阻塞 uvicorn 事件循环。

    活性保障（复用 LLMActivityProbe 的活性探针思路）：
    - 心跳帧：单帧执行超过 SSE_HEARTBEAT_INTERVAL 时输出 ": keep-alive" 注释帧，
      避免 nginx send_timeout（默认 60s）在 LLM 长静默期切断浏览器连接；keep-alive
      同步刷新 last_activity——Agent 图单节点（deep_agent 内部长 LLM 调用）可慢至分钟级，
      期间持续心跳不被误判失活；
    - 单帧卡死兜底：单次 next() 超过 SSE_MAX_FRAME_SECONDS（默认 30min）判定线程死锁，
      终止流避免永久挂起；
    - 断连协作：客户端断开（CancelledError）时调用 generator.close()。
      对直接执行型生成器，这会让其 finally 落库并停止后台线程；对**订阅型**
      生成器（如任务化对话的 run 事件流），关闭只停止订阅，执行任务由独立
      worker 继续，断线不等于取消。
    """

    def _next_in_context(gen):
        # 统一走 app_session_scope：进入上下文 + 退出必归还 session
        # （历史为本地重复实现，见 internal/lib/runtime_context.py 的说明）
        from internal.lib.runtime_context import app_session_scope

        with app_session_scope():
            try:
                return next(gen)
            except StopIteration:
                return None

    async def _stream():
        last_activity = time.monotonic()
        try:
            while True:
                # 每帧单独一个 task：心跳等待期间不并发 next，保证生成器线程安全
                frame_task = asyncio.create_task(
                    asyncio.to_thread(_next_in_context, generator)
                )
                frame_started_at = time.monotonic()
                try:
                    while True:
                        done, _ = await asyncio.wait(
                            {frame_task}, timeout=SSE_HEARTBEAT_INTERVAL
                        )
                        if done:
                            break
                        # 静默期：输出心跳帧保持连接活性。注意 frame_task 仍在运行
                        # （生成器单帧执行中，如 deep_agent 内部长 LLM 调用），keep-alive
                        # 本身就是"生成器线程仍存活"的证明——必须同步刷新 last_activity，
                        # 否则单帧耗时超过 60s（原 SSE_ACTIVITY_TIMEOUT 逻辑）会被误判为
                        # "生成器失活"而掐断整条 SSE 流（历史缺陷：深度思考最终长文丢失）。
                        last_activity = time.monotonic()
                        yield ": keep-alive\n\n"
                        # 单帧异常卡死兜底：正常慢执行（LLM 长调用）会有产出上限，
                        # 超过 SSE_MAX_FRAME_SECONDS 仍无实质帧则判定生成器线程死锁，
                        # 终止流避免永久挂起（正常执行远小于该值，不会误杀）。
                        if time.monotonic() - frame_started_at >= SSE_MAX_FRAME_SECONDS:
                            payload = {
                                "event": "error",
                                "data": {
                                    "code": "stream_frame_timeout",
                                    "message": "生成器单帧执行超时，已终止",
                                },
                            }
                            yield f"event: error\ndata:{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
                            try:
                                generator.close()
                            except Exception:
                                pass
                            return
                finally:
                    # 心跳等待期间若被取消（客户端断连），取消未完成的帧任务
                    frame_task.cancel()
                frame = frame_task.result()
                if frame is None:
                    break
                last_activity = time.monotonic()
                yield frame
        except asyncio.CancelledError:
            # 客户端断连：协作关闭生成器。直接执行型生成器会触发 finally 落库并
            # 停止后台线程；订阅型生成器只停止订阅，任务由独立 worker 继续。
            try:
                generator.close()
            except Exception:
                pass
            raise
        except Exception as error:
            logging.exception("异步流式响应生成失败: %s", error)
            try:
                from internal.core.agent.failure_utils import (
                    build_failure_observation,
                    classify_failure_event,
                )

                failure_event = classify_failure_event(error)
                payload = {
                    "event": failure_event.value,
                    "observation": build_failure_observation(error, "异步流式响应执行失败"),
                }
                yield f"event: {failure_event.value}\ndata:{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
            except Exception:
                pass

    return _sse_stream_response(_stream())


def _sse_stream_response(iterator):
    """构造 SSE 流式响应（全部 SSE 出口的唯一构造入口）。

    ⚠️ `timeout = None` 必须保留：Quart 的 RESPONSE_TIMEOUT 默认 60s，超时会在
    写出 chunked 终止符**之前**掐断响应——客户端读到截断流（http.client 抛
    IncompleteRead），服务端报 "ASGI callable returned without completing
    response"。长对话/深度思考单帧可远超 60s（SSE_MAX_FRAME_SECONDS=1800），
    故响应级超时必须关闭，流的活性与终止由生成器侧（心跳 + 单帧兜底）负责。

    不显式设置 Connection：HTTP/1.1 默认持久连接，写死 "keep-alive" 会与显式
    声明 Connection: close 的客户端冲突，交由传输层按请求决定。
    """
    response = Response(iterator, mimetype="text/event-stream")
    response.timeout = None
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response


async def _resolve_account(account_id_override: str | None = None):
    """从 Authorization Bearer token 解析**用户端账号**并加载。

    凭证优先级：
    1. 用户 JWT：sub 即 account_id；若请求显式携带 account_id，则必须一致（防冒用）。
    2. 无 token：仅当显式携带 account_id 且为公开只读端点时回退（公开端点兼容），否则 401。

    **管理员 token 不再回落为用户账号**：管理员账号与用户端账号完全解耦，管理员
    不得以用户身份访问用户端接口（如需使用用户侧功能，请走用户端注册账号）。
    管理端专用的 AI 辅助端点请改用 `_resolve_admin_ai_account()`。

    返回 (account, None) 或 (None, 错误响应)。
    """
    from internal.exception import UnauthorizedException

    raw = (
        account_id_override
        or request.args.get("account_id")
        or request.headers.get("X-Account-Id")
        or ""
    )
    requested_id = None
    if raw:
        try:
            requested_id = str(UUID(str(raw)))
        except (ValueError, TypeError):
            return None, _err("invalid_param", "account_id 参数无效", 400)

    auth_header = request.headers.get("Authorization") or ""
    token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""

    if token:
        # 1) 用户 JWT（sub 即账号 ID；admin token 带 realm=admin，直接拒绝）
        try:
            from internal.service.jwt_service import JwtService

            payload = JwtService.parse_token(token)
            if payload.get("realm") == "admin":
                # 管理员 token 不得冒充用户端身份
                return None, _err("forbidden", "管理员账号不可访问用户端接口", 403)
            account_id = str(payload.get("sub") or "")
            if account_id and account_id.lower() != "none":
                if _is_user_api_blocked(request.path, request.method):
                    return None, _err("forbidden", "该接口仅管理员可用", 403)
                if requested_id and requested_id != account_id:
                    return None, _err("forbidden", "无权访问该账号", 403)
                try:
                    await _to_thread(
                        _get_services()[2].validate_access_session,
                        payload,
                    )
                except UnauthorizedException as exc:
                    # **透传服务层的具体原因**，不要统一换成通用文案：
                    # `validate_access_session` 已区分「不存在 / 被吊销（常是同类客户端
                    # 别处重新登录把自己顶掉）/ 已过期 / 密码变更」，这些对用户自助
                    # 排查差别很大（2026-11-30 整晚测试实测：用户看到「已失效」不知道
                    # 是自己另一处登录顶掉的）。仅当原文为空时才用兜底文案。
                    detail = str(exc).strip() or "登录会话已失效，请重新登录"
                    return None, _err("unauthorized", detail, 401)
                account = await asyncio.to_thread(_load_account, UUID(account_id))
                if account is None:
                    # token 有效但账号已被删除/注销：返回 404，避免调用方拿到 (None, None) 后崩溃
                    return None, _err("account_not_found", "账号不存在或已注销", 404)
                return account, None
        except UnauthorizedException:
            pass
        except Exception:
            logger.exception("async 端点解析用户凭证失败")
            return None, _err("unauthorized", "登录凭证无效", 401)

    # 2) 无 token：仅允许公开只读端点显式携带 account_id 时回退，否则拒绝。
    #    - 写操作一律拒绝：防止匿名攻击者仅凭目标 account_id 冒充任意账号执行
    #      修改/创建/删除（C-1 认证绕过修复）。
    #    - 读操作同样执行 _is_user_api_blocked 封锁检查：用户端已收敛的接口
    #      （/apps、/workflows、/api-tools 等）即使带 account_id 也不放行。
    #    - 真正的公开端点（/public/* 等）不依赖本回退，显式使用 account=None。
    #    - WebApp（/web-apps/*）已改为强制登录：无 token 一律 401，不接受
    #      account_id 免登回退（防匿名者凭 account_id 拼装访问）。
    if request.path.startswith("/web-apps/"):
        return None, _err("unauthorized", "未登录或登录已过期", 401)
    if not requested_id:
        return None, _err("unauthorized", "未登录或登录已过期", 401)
    if request.method != "GET":
        return None, _err("unauthorized", "未登录或登录已过期", 401)
    # 私有用户资源禁止匿名按 account_id 回退读取（知识库曾可凭 ?account_id=
    # 无凭证读列表/详情/文档/片段/素材预览）。公开端点应使用 account=None。
    if request.path.startswith(
        (
            "/space/",
            "/external-data-sources",
            "/documents/",
            "/tool-confirmations",
            "/subtasks/",
            "/storage/local/",
        )
    ):
        return None, _err("unauthorized", "未登录或登录已过期", 401)
    if _is_user_api_blocked(request.path, request.method):
        return None, _err("forbidden", "该接口仅管理员可用", 403)
    try:
        account = await asyncio.to_thread(_load_account, UUID(requested_id))
        if account is None:
            return None, _err("account_not_found", "账号不存在", 404)
        return account, None
    except Exception:
        logger.exception("async 端点加载 account 失败: account_id=%s", requested_id)
    return None, _err("account_not_found", "账号不存在", 404)


class _SystemBorneAccount:
    """管理端 AI 辅助调用使用的**系统身份**占位。

    管理员账号与用户端账号完全解耦，管理端 AI 辅助（Prompt 优化 / 代码助手 /
    Schema 助手）不得借用某个用户账号，也不应把成本记到任何用户头上。
    `AIService` 各方法在 `account_id is None` 时跳过计费（成本由系统承担），
    因此这里把 `.id` 暴露为 None，业务层按"无账号"处理即可。
    """

    id = None


def _bearer_token() -> str:
    """从 Authorization 头提取 Bearer token（缺失时返回空串）。"""
    auth_header = request.headers.get("Authorization") or ""
    return auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""


def _verify_admin_token(token: str):
    """校验 token 是否为**有效管理员 JWT**（realm=admin）。

    这是管理端凭证 realm 判定与 401/403 语义的**单一权威入口**：
    - 无 token / token 无法解析（过期、签名错误、密钥缺失）→ 401；
    - 解析成功但不是管理员身份（有效用户 JWT，无 realm=admin）→ 403。

    返回 (token, None) 或 (None, 错误响应)。管理员会话是否仍有效（吊销/过期）
    由调用方继续通过 `AdminUserService.get_current_admin_from_token` 判定。
    """
    from internal.exception import UnauthorizedException

    if not token:
        return None, _err("unauthorized", "管理员凭证无效", 401)

    try:
        from internal.service.jwt_service import JwtService

        payload = JwtService.parse_token(token)
    except UnauthorizedException:
        return None, _err("unauthorized", "管理员凭证无效", 401)
    except Exception:
        logger.exception("解析管理员凭证失败")
        return None, _err("unauthorized", "管理员凭证无效", 401)

    if payload.get("realm") != "admin":
        # 有效用户 JWT 携带的是用户端身份：已认证，但该接口仅管理员可用。
        return None, _err("forbidden", "该接口仅管理员可用", 403)
    return token, None


async def _resolve_admin_ai_account():
    """解析**管理端 AI 辅助端点**的调用身份。

    仅接受有效的管理员 JWT；返回系统身份占位（`id=None`），使 AI 调用不计入
    任何用户配额（系统承担成本）。**不会**回落到用户账号，保证管理员与用户端
    账号隔离。

    错误语义见 `_verify_admin_token`：
    - 无 token / token 无法解析 / 非有效管理员 → 401（未认证）。
    - 携带**有效用户 JWT** 访问 → 403（已认证但该接口仅管理员可用），与
      `_is_user_api_blocked` 的 403 语义一致。

    返回 (account, None) 或 (None, 错误响应)。
    """
    from internal.exception import UnauthorizedException

    token, err = _verify_admin_token(_bearer_token())
    if err is not None:
        return None, err

    try:
        from internal.service.admin_user_service import AdminUserService

        admin = await _to_thread(
            _get_service(AdminUserService).get_current_admin_from_token,
            token,
        )
    except UnauthorizedException:
        return None, _err("unauthorized", "管理员凭证无效", 401)
    except Exception:
        logger.exception("管理端 AI 端点解析管理员凭证失败")
        return None, _err("unauthorized", "管理员凭证无效", 401)

    if not admin:
        return None, _err("unauthorized", "管理员凭证无效", 401)
    return _SystemBorneAccount(), None


async def _resolve_admin_permission(permission_code: str | None = None):
    """解析管理员 JWT 并校验指定权限点，返回 (admin_dict, None) 或 (None, error)。

    错误语义：无凭证/无效凭证 → 401；有效用户凭证但非管理员 → 403
    （统一由 `_verify_admin_token` 判定，禁止在各调用点各写一套）。
    """
    from internal.exception import UnauthorizedException

    token, err = _verify_admin_token(_bearer_token())
    if err is not None:
        return None, err

    try:
        from internal.service.admin_user_service import AdminUserService

        admin = await _to_thread(
            _get_service(AdminUserService).get_current_admin_from_token,
            token,
        )
    except UnauthorizedException:
        return None, _err("unauthorized", "管理员凭证无效", 401)
    except Exception:
        logger.exception("解析管理员权限失败")
        return None, _err("unauthorized", "管理员凭证无效", 401)

    if not admin:
        return None, _err("unauthorized", "管理员凭证无效", 401)

    permissions = set(admin.get("permissions") or [])
    if permission_code and permission_code not in permissions:
        return None, _err("forbidden", "无权限执行该操作", 403)
    return admin, None


async def _resolve_admin_operator():
    """解析当前管理员并把其 id 包装为操作者对象（供 admin 路由审计使用）。"""
    admin, err = await _resolve_admin_permission(None)
    if err is not None:
        return None, err
    # 兼容两种形态：真实链路返回 dict，测试替身常用 SimpleNamespace
    admin_id = admin.get("id") if isinstance(admin, dict) else getattr(admin, "id", None)
    return SimpleNamespace(id=admin_id), None


async def _resolve_admin_account():
    """解析当前管理员**绑定的用户端账号**（管理端创建需落库归属的资源时使用）。

    管理员账号与用户端账号解耦：管理端创建的共享资源（如 MCP provider）需要
    记录归属账号，应取 `admin_user.account_id` 对应账号，而不是借用任意用户账号，
    更不能用 `_SystemBorneAccount`（`.id` 为 None，会把资源写成无归属孤儿）。
    未绑定账号的管理员拒绝创建，并给出明确错误。
    """
    admin, err = await _resolve_admin_permission(None)
    if err is not None:
        return None, err
    account_id = admin.get("account_id")
    if not account_id:
        return None, _err("forbidden", "当前管理员未绑定账号，无法创建归属资源", 403)
    try:
        account = await asyncio.to_thread(_load_account, UUID(str(account_id)))
    except Exception:
        logger.exception("加载管理员绑定账号失败: account_id=%s", account_id)
        account = None
    if account is None:
        return None, _err("account_not_found", "管理员绑定账号不存在", 404)
    return account, None


_ADMIN_PUBLIC_PATHS = frozenset({"/admin/auth/login"})
_ADMIN_AUTH_ONLY_PATHS = frozenset(
    {
        "/admin/auth/me",
        "/admin/auth/logout",
        "/admin/auth/password",
        "/admin/auth/theme",
    }
)


def _admin_path_segments(path: str) -> list[str]:
    return [segment for segment in str(path or "").split("/") if segment]


def _admin_match(segments: list[str], prefix: tuple[str, ...]) -> bool:
    return segments[: len(prefix)] == list(prefix)


def _admin_route_permission(method: str, path: str) -> str | None:
    """根据 HTTP 方法与路径返回所需权限 code；未登记的管理路径返回 None（fail closed）。"""
    method = str(method or "GET").upper()
    segments = _admin_path_segments(path)
    if not segments or segments[0] != "admin":
        return None

    # 认证端点由 before_request 单独处理，不进入权限映射。
    if _admin_match(segments, ("admin", "auth")):
        return None

    # 共享工具端点：上传图片等仅要求进入管理后台。
    if _admin_match(segments, ("admin", "upload-files")):
        return "admin:access"

    # 商店只读浏览。
    store_read_map = {
        ("store", "public-apps"): "app:read",
        ("store", "workflows"): "workflow:read",
        ("store", "tools"): "tool:read",
        ("store", "skills"): "skill:read",
        ("store", "mcp"): "mcp:read",
        ("store", "builtin-tools"): "builtin_tool:read",
        ("store", "mcp-providers"): "mcp:read",
    }
    for prefix, permission in store_read_map.items():
        if _admin_match(segments, ("admin", *prefix)):
            return permission

    # 管理端不提供分销能力：分销上下级绑定是**用户端独有**功能，管理员账号
    # 不得与用户端混用（管理员若需使用分销应走用户端注册账号）。以下历史路径
    # 一律拒绝（fail closed），且必须先于通用的 admin/users 分支判定，避免
    # 被重新挂载后静默落到 user:update 而获得越权。
    if _admin_match(segments, ("admin", "distribution")):
        return None
    if _admin_match(segments, ("admin", "users")) and "superior" in segments:
        return None

    # RBAC 管理。
    if _admin_match(segments, ("admin", "roles")):
        if method == "GET":
            return "role:read"
        if method == "POST":
            return "role:create"
        if method in {"PATCH", "PUT"}:
            return "role:update"
        if method == "DELETE":
            return "role:delete"
        return None
    # 会员工作机与常驻工作区（P1/P2）。全局门禁是 fail-closed：漏登记这条
    # 映射会让新路由永远 403「无权限访问该管理接口」（2026-12-10 实测踩到）。
    if _admin_match(segments, ("admin", "agent-hosts")) or _admin_match(
        segments, ("admin", "agent-workspaces")
    ):
        return "agent_host:read" if method == "GET" else "agent_host:manage"

    # 管理员 Agent 工作台（BFF）：入口只要求工作台只读权限；
    # 决议动作在服务层再按待办类型校验底层权限（agent_pool:manage / app:update /
    # tool_governance:manage / workflow:update），不在这里用单一权限放大。
    if _admin_match(segments, ("admin", "workspace")):
        return "admin_workspace:read"
    # 管理端 Agent 治理（设计 §4）。查询用 agent_pool:read；
    # 创建/更新/删除用 agent_pool:manage。
    # assignable-permissions 属只读查询 → read。
    # 必须放在通用 admin/users 等分支之前判定，避免前缀重叠被先行捕获。
    if _admin_match(segments, ("admin", "agents")):
        # 执行入口是写性质操作：即使动作本身只读，也代表"让 Agent 在后台动手"，
        # 必须持 agent_pool:manage，不允许只读权限触发。
        if method == "POST" and len(segments) >= 4 and segments[-1] == "invoke":
            return "agent_pool:manage"
        if method == "GET":
            return "agent_pool:read"
        if method in {"POST", "PATCH", "PUT", "DELETE"}:
            return "agent_pool:manage"
        # 未登记的方法 fail closed
        return None
    # 记忆治理（ADMIN-P4）：GDPR 级联删除是破坏性操作 → agent_pool:manage
    # （管理端 Agent 记忆由 admin_agent 治理语境管理）。
    # 2026-11-05 管理端记忆图谱：读取 graph/nodes → memory:read；
    # 节点降权 → memory:manage。其余 memory 方法未登记一律拒绝（fail closed）。
    if _admin_match(segments, ("admin", "memory")):
        if method == "POST" and len(segments) == 3 and segments[2] == "gdpr-delete":
            return "agent_pool:manage"
        if method == "GET" and len(segments) >= 3 and segments[2] in {"graph", "nodes"}:
            return "memory:read"
        if (
            method == "POST"
            and len(segments) >= 5
            and segments[2] == "nodes"
            and segments[-1] == "decay"
        ):
            return "memory:manage"
        return None
    if _admin_match(segments, ("admin", "permissions")):
        return "permission:read" if method == "GET" else None
    if _admin_match(segments, ("admin", "admin-users")):
        if method == "GET":
            return "admin_user:read"
        if method == "DELETE":
            # 删除（注销）管理员需独立的 delete 权限：不能与 update 混用，
            # 否则只持有"更新"权限的管理员即可删除账号（权限放大）。
            return "admin_user:delete"
        if method == "POST" and len(segments) == 2:
            return "admin_user:create"
        if method in {"PATCH", "PUT"}:
            return "admin_user:update"
        if "disable" in segments:
            return "admin_user:disable"
        if "enable" in segments or "reset-password" in segments or "sessions" in segments:
            return "admin_user:disable"
        # fail closed：未显式登记的 admin-users 方法一律拒绝。
        # 历史实现此处 `return "admin_user:update"` 兜底，会让任何新增方法
        # （如 DELETE）静默继承 update 权限而越权。
        return None

    # 用户管理。
    if _admin_match(segments, ("admin", "users")):
        if method == "GET":
            return "user:read"
        if len(segments) == 2 and method == "POST":
            # 集合级 POST /admin/users → 创建用户
            return "user:create"
        # 算力调整是「钱」相关操作，必须显式要求财务域权限，
        # 不能落到下面的兜底 user:update（否则任何能改用户资料的角色都能加减算力）。
        if "credits" in segments:
            return "plan:update"
        if "disable" in segments:
            return "user:disable"
        if "delete" in segments:
            return "user:delete"
        if method in {"PATCH", "PUT", "DELETE"} or "enable" in segments or "sessions" in segments:
            return "user:update"
        return "user:update"

    # 财务域。
    if _admin_match(segments, ("admin", "plans")):
        return "plan:read" if method == "GET" else "plan:update"
    if _admin_match(segments, ("admin", "billing-config")):
        return "plan:read" if method == "GET" else "plan:update"
    if _admin_match(segments, ("admin", "billing-reconciliations")):
        return "plan:read" if method == "GET" else "plan:update"
    if _admin_match(segments, ("admin", "redeem-code-batches")) or _admin_match(
        segments, ("admin", "redeem-codes")
    ):
        return "redeem_code:read" if method == "GET" else "redeem_code:update"
    if _admin_match(segments, ("admin", "cost-stats")):
        return "cost_stats:read"

    # 模型与供应商。
    if _admin_match(segments, ("admin", "model-providers")):
        if method == "GET":
            return "model_provider:read"
        if method == "POST" and len(segments) == 2:
            return "model_provider:create"
        if method in {"PATCH", "PUT"}:
            return "model_provider:update"
        if method == "DELETE":
            return "model_provider:delete"
        return "model_provider:update"
    if _admin_match(segments, ("admin", "models")):
        if method == "GET":
            return "model_pool:read"
        if method == "POST" and len(segments) == 2:
            return "model_pool:create"
        if method in {"PATCH", "PUT"}:
            return "model_pool:update"
        if method == "DELETE":
            return "model_pool:delete"
        return "model_pool:update"
    if _admin_match(segments, ("admin", "model-keys")) or _admin_match(
        segments, ("admin", "model-tiers")
    ) or _admin_match(segments, ("admin", "language-models")):
        return "model_pool:read" if method == "GET" else "model_pool:manage"
    if _admin_match(segments, ("admin", "model-pools")):
        return "model_pool:manage"
    if _admin_match(segments, ("admin", "model-pool")):
        return "model_pool:read" if method == "GET" else "model_pool:update"
    if _admin_match(segments, ("admin", "billing-center")):
        return "plan:read"

    # 调度平台。
    if _admin_match(segments, ("admin", "schedule-tasks")):
        if method == "GET":
            return "schedule_task:read"
        if method == "POST" and len(segments) == 2:
            return "schedule_task:create"
        if method == "POST" and len(segments) == 3 and segments[2] in {
            "parse",
            "confirm",
            "reject-suggestion",
            "humanize",
        }:
            return "schedule_task:create"
        if method in {"PATCH", "PUT"}:
            return "schedule_task:update"
        if method == "DELETE":
            return "schedule_task:delete"
        return "schedule_task:update"

    # 存储。
    if _admin_match(segments, ("admin", "storage")):
        return "storage:read" if method == "GET" else "storage:update"

    # 沙箱。
    if _admin_match(segments, ("admin", "sandbox")):
        return "sandbox:read" if method == "GET" else "sandbox:update"

    # 池定义（Agent/Tool 子池字典）。
    if _admin_match(segments, ("admin", "sub-pool-definitions")):
        return "agent_pool:read" if method == "GET" else "agent_pool:manage"
    if _admin_match(segments, ("admin", "tool-governance")):
        return "tool_governance:read" if method == "GET" else "tool_governance:manage"
    # 外部工具目录与获取提案（工具治理面）
    if _admin_match(segments, ("admin", "tool-catalog")):
        return "tool_governance:read" if method == "GET" else "tool_governance:manage"
    if _admin_match(segments, ("admin", "tool-proposals")):
        return "tool_governance:read" if method == "GET" else "tool_governance:manage"
    if _admin_match(segments, ("admin", "capability-gaps")):
        return "tool_governance:read"
    if _admin_match(segments, ("admin", "tool-lifecycle")):
        return "tool_governance:read" if method == "GET" else "tool_governance:manage"

    # 提示词、内置工具、公开 AI 能力。
    if _admin_match(segments, ("admin", "prompt-templates")):
        if method == "GET":
            return "prompt_template:read"
        if method == "DELETE":
            return "prompt_template:delete"
        return "prompt_template:update"
    if _admin_match(segments, ("admin", "builtin-tools")):
        return "builtin_tool:read" if method == "GET" else "builtin_tool:update"
    if _admin_match(segments, ("admin", "public-ai-features")):
        return "public_ai_feature:read" if method == "GET" else "public_ai_feature:update"
    # 工具计费开关：只读入口，供「工具管理 → 凭证与计费」使用；与公共 AI
    # 共用同一套存储/闸门，因此复用同一权限点，不新增 RBAC 资源。
    if _admin_match(segments, ("admin", "tool-billing-switches")):
        return "public_ai_feature:read" if method == "GET" else "public_ai_feature:update"

    # 路由质量：动作粒度权限。
    if _admin_match(segments, ("admin", "routing-quality")):
        if method == "POST" and _admin_match(segments, ("admin", "routing-quality", "feedback")):
            return "routing_quality:feedback"
        if method == "POST" and len(segments) >= 5:
            action = segments[-1]
            if action == "accept":
                return "routing_quality:accept"
            if action == "dismiss":
                return "routing_quality:dismiss"
            if action == "apply":
                return "routing_quality:apply"
            if action == "rollback":
                return "routing_quality:rollback"
        if method == "POST" and len(segments) >= 4 and "policy-changes" in segments:
            return "routing_quality:rollback"
        return "routing_quality:read"
    if _admin_match(segments, ("admin", "routing-logs")):
        return "routing_log:read" if method == "GET" else "routing_log:update"

    # 回收站。
    if _admin_match(segments, ("admin", "recycle-bin")):
        if method == "GET":
            return "recycle_bin:read"
        if "restore" in segments:
            return "recycle_bin:write"
        return "recycle_bin:write"

    # 可观测性与上线验收。
    if _admin_match(segments, ("admin", "audit-logs")) or _admin_match(
        segments, ("admin", "approval-insights")
    ):
        return "audit_log:read"
    # 管理端 run 状态/帧订阅/停止（应用调试流与管理端 Agent 对话共用）：
    # 进入管理后台即可；admin_agent run 的属主校验在路由内（非属主 403），
    # 不在此用单一权限放大到某一资源域。
    if _admin_match(segments, ("admin", "chat-runs")):
        return "admin:access"
    if _admin_match(segments, ("admin", "orchestration-release-check")):
        return "orchestration_release:read"
    if _admin_match(segments, ("admin", "orchestration-flags")):
        return "orchestration_flag:read" if method == "GET" else "orchestration_flag:update"

    # 开放 API。
    if _admin_match(segments, ("admin", "openapi")):
        if method == "GET":
            return "openapi:read"
        if "delete" in segments:
            return "openapi:delete"
        if method == "POST" and len(segments) == 3:
            return "openapi:create"
        return "openapi:update"
    # 知识库与内容资源。
    if _admin_match(segments, ("admin", "system-knowledge")) or _admin_match(
        segments, ("admin", "space", "system-knowledge-bases")
    ):
        return "system_knowledge:read" if method == "GET" else "system_knowledge:write"

    # Agent 创建提案（指挥官提案 → 管理员审批；审批会创建并发布平台 Agent）
    if _admin_match(segments, ("admin", "agent-proposals")):
        if method == "GET":
            return "app:read"
        if method == "POST":
            if len(segments) > 2 and segments[-1] in {"approve", "reject"}:
                return "app:update"
            return "app:create"
        return None

    # 自进化概览（只读）+ 手动补跑（POST /run 触发一次扫描）。
    # `run` 是「每日巩固之外唯一的手动补跑入口」——原先 else 分支返回 None，
    # 而 asgi_app 的门禁对 None 是 fail-closed → 超管点「补跑」永远 403，
    # 文案还是「无权限访问该管理接口」，看着像权限问题，实为映射漏写。
    # 两者都只读 app 数据 / 触发分析，归到 app:read / app:update。
    if _admin_match(segments, ("admin", "agent-evolution")):
        return "app:read" if method == "GET" else "app:update"

    # 合伙人分身：审核/下架/能力包目录沿用应用资源权限（不新增权限点）。
    if _admin_match(segments, ("admin", "personas")):
        return "app:read" if method == "GET" else "app:update"
    if _admin_match(segments, ("admin", "persona-capabilities")):
        return "app:read" if method == "GET" else "app:update"

    # 应用、工作流、技能、MCP、工具等通用资源：GET=read，POST 子路径=update。
    generic_resources = {
        ("apps",): ("app", "app:read", "app:create", "app:update", "app:delete"),
        ("workflows",): ("workflow", "workflow:read", "workflow:create", "workflow:update", "workflow:delete"),
        ("skills",): ("skill", "skill:read", "skill:create", "skill:update", "skill:delete"),
        ("mcp",): ("mcp", "mcp:read", "mcp:create", "mcp:update", "mcp:delete"),
        ("api-tools",): ("tool", "tool:read", "tool:create", "tool:update", "tool:delete"),
        ("tools",): ("tool", "tool:read", "tool:create", "tool:update", "tool:delete"),
    }
    for prefix, (_resource, read_code, create_code, update_code, delete_code) in generic_resources.items():
        if not _admin_match(segments, ("admin", *prefix)):
            continue
        if method == "GET":
            return read_code
        if method == "DELETE":
            return delete_code
        if method in {"PATCH", "PUT"}:
            return update_code
        if method == "POST":
            if prefix == ("skills",) and len(segments) == 3 and segments[2].startswith("import"):
                return "skill:create"
            if prefix == ("mcp",) and len(segments) == 3 and segments[2].startswith("import"):
                return "mcp:create"
            if prefix == ("api-tools",) and len(segments) == 3 and segments[2].startswith("import"):
                return "tool:create"
            if prefix == ("workflows",) and len(segments) == 3 and segments[2] == "import":
                return "workflow:create"
            if len(segments) == len(prefix) + 1:
                return create_code
            if len(segments) > 2 and segments[-1] in {"delete"}:
                return delete_code
            return update_code
        return None

    # 订单管理。
    if _admin_match(segments, ("admin", "orders")):
        return "order:view" if method == "GET" else "order:manage"
    # 提现审核。
    if _admin_match(segments, ("admin", "withdrawals")):
        return "withdraw:view" if method == "GET" else "withdraw:manage"
    # 售后退款。
    if _admin_match(segments, ("admin", "refunds")):
        return "refund:view" if method == "GET" else "refund:manage"
    # 支付配置。
    if _admin_match(segments, ("admin", "payment-configs")):
        return "payment_config:read" if method == "GET" else "payment_config:manage"
    # 邮件/短信发送配置、桌面客户端连接配置、桌面端更新检查、全局控制配置、
    # 主动动态影子统计（系统配置域；handler 自身也要求 system_config:manage）。
    if (
        _admin_match(segments, ("admin", "mail-config"))
        or _admin_match(segments, ("admin", "sms-config"))
        or _admin_match(segments, ("admin", "desktop-client-config"))
        or _admin_match(segments, ("admin", "desktop-update"))
        or _admin_match(segments, ("admin", "push-config"))
        or _admin_match(segments, ("admin", "global-control-config"))
        or _admin_match(segments, ("admin", "proactive-stats"))
    ):
        return "system_config:manage"

    return None


# 用户端已收敛：这些接口不再被保留的用户界面消费，普通用户 JWT 一律拒绝。
# admin 端有独立路径（/admin/*），不受影响；web-apps/public 走各自 token/公开通道。
# “我的应用”及其应用商店添加（fork）链路为当前用户端产品能力，允许普通用户访问。
_USER_API_BLOCKED_PREFIXES = (
    "/admin",
    # /memory/write 与 /memory/retrieve 已放行：用户端与 admin 端共用同一套记忆服务，
    # 仅主体键不同（用户 JWT → for_user，admin JWT → for_admin）。路由内部从 JWT
    # 解析主体，绝不信任客户端传入的 account_id/owner_key；健康检查仍仅管理员可用。
    "/memory/health",
    "/analysis/",
    "/tags",
    "/language-models",
    "/space/system-knowledge-bases",
    "/openapi/api-keys",
    "/platform/",
    "/routing-logs/summary",
    "/ai/optimize-prompt",
    "/ai/chat",
    "/ai/openapi-schema-chat",
    "/ai/mcp-schema-chat",
    "/api/async/chat/completion",
    "/async/chat/completion",
    # 注：`/upload-files/file` 曾在此清单（管理员专用）。2026-12-04 起它是对话附件的
    # **文档上传入口**（用户传 PDF/PPT 等），必须对普通用户开放。安全边界改由
    # 「白名单扩展名 + 单文件体积上限 + upload_file 归属校验」保证，不再依赖路径黑名单。
)

# 资源管理接口的用户域版本已无 UI 消费；写操作与只读 GET 一律拒绝普通用户 JWT。
_USER_API_BLOCKED_WRITE_PREFIXES = (
    "/apps",
    "/workflows",
    "/api-tools",
    "/mcp-providers",
    "/skills",
    "/builtin-tools",
)

_USER_API_BLOCKED_READ_PREFIXES = (
    "/apps",
    "/workflows",
    "/api-tools",
    "/mcp-providers",
    "/skills",
    "/builtin-tools",
)


def _is_user_api_blocked(path: str, method: str = "GET") -> bool:
    """判断用户 JWT 是否禁止访问该路径。"""
    normalized = str(path or "").strip()
    if any(
        normalized == prefix or normalized.startswith(prefix)
        for prefix in _USER_API_BLOCKED_PREFIXES
    ):
        return True

    # 会话变量（变量抽屉）仅管理端调试消费，用户 JWT 一律拒绝；
    # 置顶/取消置顶是用户端会话列表能力（shared/services/conversation.ts），必须放行，
    # 否则用户 token 调 POST /conversations/<id>/is-pinned 会恒 403。
    if normalized.startswith("/conversations/") and "/variables" in normalized:
        return True
    if normalized.startswith("/tool-confirmations") and not (
        # 列表放行：审批中心（用户端）用它列出**自己的**待审批与历史；
        # service 层按 owner_account_id 强制过滤，不存在越权面。
        normalized == "/tool-confirmations"
        or normalized.endswith("/confirm")
        or normalized.endswith("/cancel")
        or normalized.endswith("/redirect")
        or (
            normalized.startswith("/tool-confirmations/")
            and normalized.count("/") == 2
        )
    ):
        return True

    write_method = str(method or "GET").upper()
    if write_method == "GET":
        return any(
            normalized == prefix or normalized.startswith(prefix + "/")
            for prefix in _USER_API_BLOCKED_READ_PREFIXES
        )
    return any(
        normalized == prefix or normalized.startswith(prefix + "/")
        for prefix in _USER_API_BLOCKED_WRITE_PREFIXES
    )


def _field(raw, default=None):
    """构造 duck-type 表单字段（.data 访问）。"""
    return SimpleNamespace(data=raw if raw is not None else default)


def _int_arg(name, default):
    """解析整型 query 参数，非法或缺失时返回默认值。"""
    raw = request.args.get(name)
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def _to_thread(fn, *args, **kwargs):
    """把同步 service 调用移入线程池，避免阻塞 uvicorn 事件循环。

    统一在运行时容器上下文中执行：同步服务层依赖 current_app.extensions /
    db.session 等容器能力，缺省会并发 500。同时显式复制当前 contextvars，
    保证线程内仍能读取 internal.context.request / has_request_context。

    实现委托 `internal.lib.runtime_context.run_in_app_context`——**session 归还
    统一由该辅助负责**（try/finally + db.session.remove()），避免各处重复实现
    导致遗漏（历史上 service 层自建线程正是漏在这条网外）。
    """
    from internal.lib.runtime_context import run_in_app_context

    return asyncio.to_thread(run_in_app_context(fn), *args, **kwargs)
