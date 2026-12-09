"""builtin provider 对用户主机 worker 的调用客户端（单一权威入口）。

`host_os`（`/file`、`/recycle`、`/snapshot`、`/exec`）、`browser_automation`
（`/browser`）、`computer_control`（`/control`）对 worker 的调用逻辑完全一致：
按账号动态解析桌面 bridge → 静态凭证回退 → POST + Bearer 鉴权 → 统一错误处理。
历史上每个工具各写一份，这里收敛为唯一实现；各工具模块保留同名薄包装
`_call_worker`，既是既有单测的注入点，也让工具文件只表达各自的端点语义。
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable

logger = logging.getLogger(__name__)

# 云端执行目标下仍允许走 worker 的端点：浏览器是唯一有云端等价能力的设备类工具
# （容器 llmops-browser-worker）。终端/文件/GUI/电脑控制必须显式选设备，不能把
# 云端会话静默派给某台电脑或共享宿主机。
CLOUD_ALLOWED_WORKER_PURPOSES = frozenset({"/browser"})


def _cloud_device_required_result() -> dict[str, Any]:
    from internal.service.desktop_bridge_resolver import (
        CLOUD_DEVICE_REQUIRED_MESSAGE,
    )

    return {
        "ok": False,
        "error": CLOUD_DEVICE_REQUIRED_MESSAGE,
        "error_code": "device_required",
        # 与 desktop_offline 同语义：模型必须停止，不要改用终端/沙箱/静态抓取绕路
        "hard_stop": True,
        "fallback_forbidden": ["os_terminal", "execute_code", "web_extract"],
    }


def _execution_target_device_id(payload: dict[str, Any]) -> tuple[str, Any]:
    """返回本次调用的有效 device_id 与当前执行目标。

    - 设备目标：覆盖工具 payload 里的空 device_id（工具实例在云端/设备两种场景
      共用，不能在构造时写死）；
    - 云端目标：保持空 device_id，由 resolver 跳过默认设备；
    - 未注入目标（legacy 后台调用）：沿用 payload。
    """
    from internal.core.agent.execution_target_context import (
        current_execution_target,
    )

    target = current_execution_target()
    requested = str(payload.get("device_id") or "").strip()
    if target is not None and target.is_device:
        requested = target.device_id
    return requested, target



def _inject_session_scopes(payload: dict[str, Any]) -> dict[str, Any]:
    """注入会话工作区授权目录（payload.session_scopes）。

    授权来源：用户在会话内经 os_workspace_scope 批准过的目录（SessionScopeService）。
    所有本机工具统一经本函数获得授权，worker 侧按「安全根 ∪ 会话授权根」校验。
    查询失败按无授权处理（fail-closed：宁可在安全根内受限，也不放宽边界）。
    """
    session_id = str(payload.get("session_id") or "").strip()
    account_id = payload.get("requester")
    if not session_id or not account_id:
        return payload
    # 身份参数曾被模型以 "user" 之类角色名覆盖 → SQL account_id='user'::UUID
    # 抛 DataError 并让整个事务进入 aborted 状态（后续所有查询全崩）。
    # 这里 fail-closed：非法账号标识直接按无授权处理，绝不下发坏 SQL。
    try:
        from uuid import UUID as _UUID

        _UUID(str(account_id))
    except (TypeError, ValueError):
        logger.warning("会话授权查询跳过：非法 account_id=%r", account_id)
        return payload
    try:
        from app.http.module import injector
        from internal.service.session_scope_service import SessionScopeService

        roots = injector.get(SessionScopeService).list_active_roots(
            account_id=account_id, session_id=session_id
        )
    except Exception:
        logger.warning("查询会话工作区授权失败（按无授权执行）", exc_info=True)
        return payload
    if not roots:
        return payload
    return {**payload, "session_scopes": roots}


def _resolve_gateway_mode() -> str:
    """设备网关路由模式（admin 配置优先、env 兜底、默认 off；异常按 off fail-safe）。"""
    try:
        from app.http.module import injector
        from internal.service.desktop_client_config_service import (
            DesktopClientConfigService,
        )

        return injector.get(DesktopClientConfigService).resolve_gateway_mode()
    except Exception:
        return "off"


def _try_gateway(
    device_id: str,
    *,
    purpose: str,
    payload: dict[str, Any],
    timeout: int,
) -> dict[str, Any] | None:
    """尝试经设备网关下发一次；返回 None 表示「本次不走网关」（继续直连）。

    - 仅当调用方**已明确设备**（payload.device_id）时可用：网关按 device_id 路由，
      未绑定设备的自动解析调用仍走直连（P2 execution_target 再统一）。
    - 设备链路不在线或网关异常 → None（由调用方决定直连兜底或报错）。
    - 一旦下发成功（返回 dict），调用方必须以其为最终结果，**不得再回退直连**，
      避免同一指令在设备上重复执行。
    """
    device_id = str(device_id or "").strip()
    if not device_id:
        return None
    try:
        from app.http.module import injector
        from internal.service.device_gateway_service import DeviceGatewayService

        gateway = injector.get(DeviceGatewayService)
        if not gateway.is_online(device_id):
            return None
        return gateway.call_device(device_id, purpose=purpose, payload=payload, timeout=timeout)
    except Exception:
        logger.warning(
            "设备网关调用失败，按未走网关处理 device=%s purpose=%s", device_id, purpose, exc_info=True
        )
        return None


def resolve_direct_worker(
    payload: dict[str, Any],
    *,
    purpose: str,
    static_url_env: str = "OS_AUTOMATION_URL",
    static_token_env: str = "OS_AUTOMATION_TOKEN",
    unavailable_error: str | None = None,
) -> tuple[str, str] | dict[str, Any]:
    """解析**直连** worker 的目标 URL 与 token（不经设备网关）。

    返回 ``(url, token)``；无法解析时返回 ``{"ok": False, "error": ...}``
    （可直接作为工具结果返回）。``call_host_worker`` 与 ``stream_host_worker``
    共用本函数，保证「按账号解析桌面 bridge → 静态回退」只有一份实现。
    """
    from internal.service.desktop_bridge_resolver import (
        resolve_desktop_bridge,
        resolve_unavailable_message,
    )
    from internal.service.tool_credential_resolver import get_tool_credential

    requested_device, target = _execution_target_device_id(payload)
    if (
        target is not None
        and target.is_cloud
        and not requested_device
        and purpose not in CLOUD_ALLOWED_WORKER_PURPOSES
    ):
        # 云端会话 + 没选设备：本机类工具必须显式失败，绝不猜一台机器执行
        return _cloud_device_required_result()
    # 优先按账号动态解析已注册的桌面设备 bridge；cloud 目标由 resolver 直接返回 None
    resolved = resolve_desktop_bridge(
        payload.get("requester"),
        purpose=purpose,
        device_id=requested_device or None,
    )
    if resolved:
        bridge_url, bridge_token = resolved
        endpoint = bridge_url.rstrip("/") + purpose
        token = bridge_token
    elif requested_device:
        # 指定设备不可用（离线/已解绑）：不回退静态配置，且不使用「无桌面设备」特化文案
        # （computer_control/browser 的 unavailable_error 是“去装桌面端”语义，此处不适用）
        return {
            "ok": False,
            "error": resolve_unavailable_message(requested_device),
            "error_code": "desktop_offline",
        }
    else:
        # 回退静态配置（独立 worker / 容器内 worker）。
        # 云端执行目标只有 /browser 会走到这里（其它端点已在上方直接失败）。
        endpoint = get_tool_credential(static_url_env)
        token = get_tool_credential(static_token_env)
    if not endpoint or not token:
        if target is not None and target.is_cloud:
            return {
                "ok": False,
                "error": (
                    "云端浏览器未配置（BROWSER_AUTOMATION_URL/TOKEN），且当前会话没有选择桌面设备。"
                    "请让管理员配置云端浏览器，或在会话中选择一台在线设备后重试。"
                ),
                "error_code": "desktop_offline",
            }
        return {
            "ok": False,
            "error": unavailable_error or resolve_unavailable_message(requested_device),
            "error_code": "desktop_offline",
        }
    url = endpoint if endpoint.rstrip("/").endswith(purpose) else endpoint.rstrip("/") + purpose
    return url, token


def annotate_desktop_unavailable(result: Any) -> Any:
    """给桌面端不可用错误补「硬停止」语义（**所有本机工具的单一入口**）。

    桌面端离线时，模型最容易的错误是反复重试同一工具，或在回复里把
    「设备不在线」这句说明重复多遍（2026-12-09 AB 实测：`os_terminal`
    连调 5 次、离线提示在最终回答里出现 4 段）。

    在工具结果里显式标记 ``hard_stop`` / ``fallback_forbidden``，让图层的
    ``_tools_after_condition`` 在本轮收口，而不是靠模型自觉。

    2026-12-09：此前只有 ``browser_action`` / ``computer_action`` 显式调用本
    函数，``host_os`` 系列（os_terminal / os_file_task / os_snapshot /
    os_recycle_bin …）全部裸返回错误 → 重试不止。现由 ``call_host_worker``
    / ``stream_host_worker`` 内部统一调用（所有本机工具的唯一出口），
    单个工具不再各写一份。
    """
    if not isinstance(result, dict) or result.get("ok"):
        return result
    code = str(result.get("error_code") or "")
    if code not in {
        "desktop_offline",
        "desktop_unreachable",
        "desktop_unauthorized",
        "desktop_outdated",
    }:
        return result
    if result.get("hard_stop"):
        # 幂等：browser_action / computer_action 既经本函数出口、又自己显式调用一次，
        # 重复标注会把这句「【停止】」拼两遍（实测确认）。
        return result
    result["hard_stop"] = True
    result["fallback_forbidden"] = ["os_terminal", "execute_code", "web_extract"]
    result["error"] = (
        f"{result.get('error') or '桌面端不可用'}\n"
        "【停止】依赖桌面端的能力不可用；不要用终端、沙箱或静态抓取替代，"
        "也不要在本轮反复重试同一工具。"
        "请一次性告知用户「需要在电脑上打开客户端并确认在线」，然后结束本轮等待用户反馈。"
    )
    return result


def _call_host_worker_raw(
    payload: dict[str, Any],
    *,
    purpose: str,
    error_prefix: str,
    static_url_env: str = "OS_AUTOMATION_URL",
    static_token_env: str = "OS_AUTOMATION_TOKEN",
    unavailable_error: str | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """调用用户主机 worker 的指定端点。

    Args:
        payload: 请求体（须含 requester 以便按账号解析桌面设备）。
        purpose: worker 端点路径，如 "/file"、"/exec"、"/browser"、"/control"。
        error_prefix: 网络异常时的中文前缀（如 "调用本机终端失败"）。
        static_url_env / static_token_env: 无桌面设备时的静态回退环境变量名。
        unavailable_error: 无任何可用连接时的错误文案；缺省用统一引导文案
            （DESKTOP_UNAVAILABLE_MESSAGE）；computer_control 传其特化文案。
        timeout: urllib 超时（秒）；执行类端点应大于命令自身的超时。
    """
    payload = _inject_session_scopes(payload)

    # 0.执行目标（会话级）：设备目标覆盖工具 payload 里的空 device_id；云端目标
    #   不注入。工具实例是预构建的，不能在构造时写死设备。
    requested_device, execution_target = _execution_target_device_id(payload)
    if execution_target is not None and execution_target.is_device:
        payload = {**payload, "device_id": requested_device}
    gateway_mode = _resolve_gateway_mode()

    # 0.1 网关优先（gateway_mode=prefer 且已绑定设备）：下行走常驻链路，绕过 NAT。
    #     网关一旦下发即以其结果为最终结果，绝不回退直连（防设备重复执行）。
    if gateway_mode == "prefer":
        gateway_result = _try_gateway(
            requested_device, purpose=purpose, payload=payload, timeout=timeout
        )
        if gateway_result is not None:
            return gateway_result

    # 1.直连目标解析（按账号解析桌面 bridge → 静态回退）：与 stream_host_worker 共用
    target = resolve_direct_worker(
        payload,
        purpose=purpose,
        static_url_env=static_url_env,
        static_token_env=static_token_env,
        unavailable_error=unavailable_error,
    )
    if isinstance(target, dict):
        return target
    url, token = target
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        raw_error = str(error_payload.get("error", str(exc)))
        # 401/unauthorized 是可读性最差的一类失败：桥返回的裸 error 对用户毫无信息量
        # （实测：设备心跳超出租约（180s）后服务端回退静态 token → 桥拒收 → 用户只看到
        # "unauthorized"，既不知道是桌面端离线，也不知道该怎么办）。翻译成可操作提示，
        # 同时保留原始错误码供排障。
        if exc.code == 401 or raw_error.strip().lower() == "unauthorized":
            return {
                "ok": False,
                "error": (
                    "桌面端未连接或凭据已过期：请打开桌面端并登录（登录后设备会自动注册，"
                    "约几秒后即可重试）；若桌面端刚重启，请稍候再试。"
                ),
                "error_code": "desktop_unauthorized",
                "detail": raw_error,
            }
        # 404/not_found：桥或 worker 不含该路由——最常见成因是**桌面端版本较旧**
        # （新能力需随客户端发版生效；旧版 bridge/网关对未知 purpose 直接拒收）。
        # 翻译成可操作的升级提示，避免用户只看到裸的 not_found。
        if exc.code == 404 or raw_error.strip().lower() == "not_found" or "不支持的指令类型" in raw_error:
            return {
                "ok": False,
                "error": (
                    "当前桌面客户端版本较旧，暂不支持该能力：请更新桌面端后再试"
                    "（更新随客户端安装包发布，无需其他操作）。"
                ),
                "error_code": "desktop_outdated",
                "detail": raw_error,
            }
        return {"ok": False, "error": raw_error}
    except Exception as exc:
        # fallback 模式：仅对**网络类失败**（连接失败/超时等 OSError；HTTPError 已在上面
        # 单独处理、JSON 解析失败走 ValueError 不在此列）且设备链路在线时，经网关重试一次。
        # 注意判定在 urlopen 之外：响应已成功返回后绝不重试，避免设备重复执行。
        if gateway_mode == "fallback" and isinstance(exc, OSError):
            gateway_result = _try_gateway(
                requested_device, purpose=purpose, payload=payload, timeout=timeout
            )
            if gateway_result is not None:
                return gateway_result
        return {
            "ok": False,
            "error": (
                f"{error_prefix}: 桌面端未连接或不可达（{exc}）。"
                "请确认桌面端已启动并登录（登录后约几秒自动注册），再重试。"
            ),
            "error_code": "desktop_unreachable",
            "detail": str(exc),
        }


def call_host_worker(
    payload: dict[str, Any],
    *,
    purpose: str,
    error_prefix: str,
    static_url_env: str = "OS_AUTOMATION_URL",
    static_token_env: str = "OS_AUTOMATION_TOKEN",
    unavailable_error: str | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """调用用户主机 worker（**唯一出口**：本函数统一给桌面不可用错误补硬停止语义）。

    所有本机工具（os_terminal / os_file_task / os_snapshot / os_recycle_bin /
    browser_action / computer_action …）都走这里，因此 hard_stop / fallback_forbidden
    的注入只需一处，工具层不再各写一份。

    为什么必须在出口统一补（2026-12-09 AB 实测）：桌面端离线时，
    `os_terminal` 只返回裸错误 → 模型以为可以重试 → 连调 5 次，最终回答里把
    「客户端不在线」重复了 4 段。browser/computer 早就有 annotate，host_os 系列
    全部漏接，是典型的「同一语义多处各写一份」断链。

    目录授权信号也在同一出口转译（`annotate_scope_*`）：worker 判定的裸文本
    「目录越界」→ `needs_scope_grant`；cwd 被静默回退 → 显式提示。
    判定本身仍由 worker 负责（它才知道该机器的 safe_root），API 只做信号转译。
    """
    from internal.service.host_scope_guard import (
        annotate_cwd_fallback,
        annotate_scope_violation,
    )

    # 在包装层先注入一次：下面 annotate_scope_violation 需要用注入后的
    # session_scopes 判断「已授权却仍被拒」（DB 与 worker 边界不一致）。
    # raw 内部还会再注入一次（幂等，只是多一次只读查询），保持 stream 路径一致。
    enriched = _inject_session_scopes(payload)
    result = _call_host_worker_raw(
        enriched,
        purpose=purpose,
        error_prefix=error_prefix,
        static_url_env=static_url_env,
        static_token_env=static_token_env,
        unavailable_error=unavailable_error,
        timeout=timeout,
    )
    result = annotate_desktop_unavailable(result)
    # 目录越界 → needs_scope_grant（带可申请路径 + 申请指引）
    result = annotate_scope_violation(
        result,
        requested_path=str(enriched.get("path") or ""),
        session_scopes=enriched.get("session_scopes") or (),
    )
    # cwd 被静默回退到安全根 → 显式告知（命令已执行，不掩盖事实）。
    # 键名是 `working_dir`（os_terminal 的 payload 约定），不是 `cwd`。
    result = annotate_cwd_fallback(
        result,
        requested_cwd=str(enriched.get("working_dir") or enriched.get("cwd") or ""),
    )
    return result


def _kill_remote_stream_task(payload: dict[str, Any], task_id: str) -> None:
    """请求设备终止流式命令（杀整棵进程树）；失败只记日志，不阻断停止流程。"""
    try:
        result = call_host_worker(
            {
                "task_id": task_id,
                "requester": str(payload.get("requester") or ""),
                "device_id": str(payload.get("device_id") or ""),
            },
            purpose="/exec_kill",
            error_prefix="停止设备命令失败",
            timeout=10,
        )
        if not result.get("ok"):
            logger.warning(
                "设备命令停止未确认 task_id=%s result=%s", task_id, result
            )
    except Exception:  # noqa: BLE001 - 停止是尽力而为，异常不应冒泡
        logger.warning("设备命令停止请求失败 task_id=%s", task_id, exc_info=True)


def stream_host_worker(
    payload: dict[str, Any],
    *,
    on_frame: Callable[[dict[str, Any]], None],
    purpose: str = "/exec_stream",
    error_prefix: str = "调用本机终端失败",
    static_url_env: str = "OS_AUTOMATION_URL",
    static_token_env: str = "OS_AUTOMATION_TOKEN",
    unavailable_error: str | None = None,
    timeout: int = 420,
) -> dict[str, Any]:
    """流式调用 worker 的 NDJSON 端点（**唯一出口**：统一补硬停止与目录授权信号）。"""
    from internal.service.host_scope_guard import (
        annotate_cwd_fallback,
        annotate_scope_violation,
    )

    enriched = _inject_session_scopes(payload)
    result = annotate_desktop_unavailable(
        _stream_host_worker_raw(
            enriched,
            on_frame=on_frame,
            purpose=purpose,
            error_prefix=error_prefix,
            static_url_env=static_url_env,
            static_token_env=static_token_env,
            unavailable_error=unavailable_error,
            timeout=timeout,
        )
    )
    result = annotate_scope_violation(
        result,
        requested_path=str(enriched.get("path") or ""),
        session_scopes=enriched.get("session_scopes") or (),
    )
    result = annotate_cwd_fallback(
        result,
        requested_cwd=str(enriched.get("working_dir") or enriched.get("cwd") or ""),
    )
    return result


def _stream_host_worker_raw(
    payload: dict[str, Any],
    *,
    on_frame: Callable[[dict[str, Any]], None],
    purpose: str = "/exec_stream",
    error_prefix: str = "调用本机终端失败",
    static_url_env: str = "OS_AUTOMATION_URL",
    static_token_env: str = "OS_AUTOMATION_TOKEN",
    unavailable_error: str | None = None,
    timeout: int = 420,
) -> dict[str, Any]:
    """流式调用 worker 的 NDJSON 端点，逐帧回调并返回最终 result 帧。

    协议要求（新系统不保留旧 worker 兼容层）：
    - 请求体必须携带服务端预生成的 ``task_id``；
    - ``start`` 帧必须回传同一 ``task_id``（停止句柄已登记）；
    - 非 NDJSON / 缺 ``task_id`` / 流未返回任何帧 → 明确报错，**不回退、不重跑**
      （回退重跑可能重复执行命令，副作用不可控）。

    返回 dict 语义（调用方必须区分）：
    - 成功：与 ``/exec`` 同形的最终结果（ok/exit_code/stdout/stderr/changes…）；
    - ``fallback: "exec"`` **仅用于设备网关模式**（Redis 请求/响应无法承载 NDJSON）；
    - 其他 ``ok: False``：执行已开始或协议不匹配，禁止回退重跑。
    """
    payload = _inject_session_scopes(payload)
    if _resolve_gateway_mode() == "prefer":
        return {"ok": False, "error": "streaming_not_supported", "fallback": "exec"}

    target = resolve_direct_worker(
        payload,
        purpose=purpose,
        static_url_env=static_url_env,
        static_token_env=static_token_env,
        unavailable_error=unavailable_error,
    )
    if isinstance(target, dict):
        return target
    url, token = target
    # 停止协议：服务端预生成 task_id 随请求下发；用户点停止时调用 /exec_kill，
    # 设备端据此杀掉整棵进程树（不依赖流是否还在读）。
    stream_task_id = str(payload.get("task_id") or "").strip() or uuid.uuid4().hex
    payload = {**payload, "task_id": stream_task_id}

    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
    )
    final: dict[str, Any] | None = None
    # started：是否已收到任一帧（含 start）。一旦开始，就说明命令已在用户机器上
    # 执行，任何后续失败都不能回退重跑（防重复副作用）。
    started = False
    abort_handler: Any = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            from internal.core.agent.tool_runtime import register_tool_cancel_handler

            close_stream = getattr(response, "close", None)

            def _abort_stream() -> None:
                """停止：关本地流 + 通知设备杀进程树（异步，不拖慢停止响应）。"""
                if callable(close_stream):
                    close_stream()
                threading.Thread(
                    target=_kill_remote_stream_task,
                    args=(payload, stream_task_id),
                    daemon=True,
                    name="exec-stream-kill",
                ).start()

            abort_handler = _abort_stream
            register_tool_cancel_handler(abort_handler)
            content_type = str(response.headers.get("Content-Type") or "").lower()
            if "ndjson" not in content_type:
                # 非流式响应 = worker 未实现停止协议：明确失败，不回退执行第二遍
                return {
                    "ok": False,
                    "error": f"{error_prefix}：设备端 worker 未实现流式停止协议，请升级桌面端",
                    "error_code": "worker_protocol_mismatch",
                }
            from internal.core.agent.tool_runtime import is_tool_cancelled

            protocol_error = ""
            for raw_line in response:
                if is_tool_cancelled():
                    # 用户停止：关闭流并返回明确结果；命令可能已执行，不能自动重跑
                    return {
                        "ok": False,
                        "error": f"{error_prefix}：用户已停止（命令可能已执行，请勿直接重试）",
                        "cancelled": True,
                    }
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    frame = json.loads(line)
                except Exception:  # noqa: BLE001 - 跳过坏帧，不影响执行
                    continue
                if not isinstance(frame, dict):
                    continue
                frame_type = str(frame.get("type") or "")
                if frame_type == "result":
                    result = frame.get("result")
                    final = result if isinstance(result, dict) else None
                    continue
                if frame_type == "start":
                    frame_task_id = str(frame.get("task_id") or "")
                    if frame_task_id != stream_task_id:
                        protocol_error = (
                            f"{error_prefix}：设备端 worker 未回传停止句柄（task_id 不匹配），"
                            "请升级桌面端；命令可能已在执行"
                        )
                        if callable(close_stream):
                            close_stream()
                        break
                started = True
                try:
                    on_frame(frame)
                except Exception:  # noqa: BLE001 - 进度回调只是旁路
                    pass
    except urllib.error.HTTPError as exc:
        if not started:
            hint = "（worker 未实现流式停止协议）" if exc.code in (404, 405) else ""
            return {
                "ok": False,
                "error": f"{error_prefix}：流式执行启动失败 HTTP {exc.code}{hint}",
                "error_code": "worker_protocol_mismatch" if exc.code in (404, 405) else "stream_http_error",
            }
        return {
            "ok": False,
            "error": f"{error_prefix}（增量输出中断，命令可能已执行）: HTTP {exc.code}",
        }
    except Exception as exc:  # noqa: BLE001 - 连接/读取异常按中断处理
        if not started:
            return {
                "ok": False,
                "error": f"{error_prefix}：流式执行启动失败（{exc}）",
                "error_code": "stream_start_failed",
            }
        return {
            "ok": False,
            "error": f"{error_prefix}（增量输出中断，命令可能已在用户机器上执行完成）: {exc}",
        }
    finally:
        if abort_handler is not None:
            from internal.core.agent.tool_runtime import unregister_tool_cancel_handler

            unregister_tool_cancel_handler(abort_handler)

    if protocol_error:
        return {
            "ok": False,
            "error": protocol_error,
            "error_code": "worker_protocol_mismatch",
        }
    if final is None:
        if not started:
            return {
                "ok": False,
                "error": f"{error_prefix}：流式执行未返回任何帧（worker 协议不匹配或连接中断）",
                "error_code": "stream_no_frames",
            }
        return {"ok": False, "error": f"{error_prefix}：增量流已结束但未收到最终结果"}
    return final
