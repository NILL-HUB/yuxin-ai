"""浏览器自动化工具。

通过外部 browser automation worker（Playwright）执行受限的浏览器操作。
平台侧默认关闭：未配置 BROWSER_AUTOMATION_URL / BROWSER_AUTOMATION_TOKEN 时
返回明确错误，不会执行任何浏览器动作。风险按动作分档：navigate/snapshot 等
只读观察免确认；click/type/press 等会改变页面或提交数据的动作按 medium 风险
做一次轮内确认（管理端可强制升级为 high）。

会话与取消（2026-10-30）：
- 平台会话 id（conversation_id）随每次调用传给 worker，worker 据此复用同一个
  浏览器页面。历史实现每次动作都新建浏览器，navigate 后的 type 必然在空白页
  上等 30 秒超时（用户实测的 ``Page.fill: Timeout 30000ms exceeded``）。
- 用户点「停止」时，执行器把 CancelToken 绑到本工具；本工具在独立看门狗线程里
  轮询令牌，命中后立即向 worker 发 ``cancel``（关闭页面），正在执行的 Playwright
  动作会立刻以 Target closed 结束，而不是继续跑满超时。

定位工作流（参考 ZCode control-browser）：
- ``navigate`` / ``snapshot`` 的结果包含 ``elements``（可见输入框/按钮/链接及建议
  选择器）。模型应先 snapshot 再按页面事实选择 selector；失败时 worker 也会回传
  ``elements``，不要重复同一个选择器。
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import annotate_desktop_unavailable, call_host_worker


logger = logging.getLogger(__name__)


class BrowserActionInput(BaseModel):
    """浏览器操作输入。"""

    action: Literal[
        "navigate",
        "snapshot",
        "click",
        "type",
        "scroll",
        "back",
        "press",
        "get_images",
        "console",
        "screenshot",
        # P0（2026-12-10）：保存当前登录态 / 清除已保存的登录态
        "save_login",
        "clear_login",
        # P2（2026-12-10）：工作区模式下的文件互通（shell 下载 → 浏览器上传）
        "upload_file",
        "download_file",
    ] = Field(
        "navigate",
        description=(
            "浏览器操作：navigate=打开页面，snapshot=读取页面文本与可交互元素"
            "（含建议选择器），click=点击元素，type=填充输入，scroll=滚动到元素，"
            "back=返回，press=按键（Enter/Escape 等），get_images=列出页面图片，"
            "console=读取页面控制台日志，screenshot=截取当前页面，"
            "save_login=把当前页面的登录态保存下来（之后长期复用），"
            "clear_login=清除已保存的登录态（退出登录），"
            "upload_file=把工作区 /work 下的文件上传到页面文件框（需 selector+path），"
            "download_file=点击下载并保存到工作区 /work（需 selector+path）"
        ),
    )
    url: str = Field(
        "",
        description="目标 URL（仅 http/https）；navigate/snapshot/console 必填",
    )
    selector: str = Field(
        "",
        description=(
            "元素定位：优先使用 snapshot 返回的 selector（如 #email、"
            "input[type=\"email\"]、role=button[name=\"登录\"]、placeholder=邮箱）；"
            "click/type/scroll 必填，press 可选"
        ),
    )
    text: str = Field(
        "",
        description="type 操作要填入的文本，或 press 操作的按键名（如 Enter/Escape/ArrowDown）",
    )
    wait_ms: int = Field(
        0,
        ge=0,
        le=60000,
        description="操作后等待毫秒数，默认 0",
    )
    timeout: int = Field(
        30000,
        ge=1000,
        le=120000,
        description="浏览器操作超时毫秒数，默认 30000（locator 等待内部上限 10s）",
    )
    path: str = Field(
        "",
        description=(
            "upload_file 要上传的容器内文件路径，或 download_file 的保存路径"
            "（必须以 /work/ 开头；仅在工作区模式下有效）"
        ),
    )


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


# 单个 Agent 轮次内的浏览器动作预算：这是**安全网**，不是行为控制。
# 行为控制交给 Agent 循环守卫（同一动作签名重复 3 次即拦截，见 failure_policy）。
# 预算默认 60 次，80% 时返回收尾提醒；到顶才结束本轮，并明确告知可继续。
MAX_ACTIONS_PER_RUN = 60
BUDGET_WARNING_RATIO = 0.8

# ── 工作区模式（P2，2026-12-10）────────────────────────────────────────
# 会员若有常驻工作区，浏览器优先跑在**工作区容器内**：shell 与浏览器共享
# /work，于是「shell 下载 → 浏览器上传」天然成立（P0 的独立 worker 没有共享
# 文件系统，做不到）。
#
# 降级策略：容器里没起桥（旧镜像 / 内存不足 / curl 失败）时，**静默回退**
# 到 P0 云端浏览器，并把该账号标记冷却 5 分钟，避免每次动作都先失败一次。
_WORKSPACE_BROWSER_COOLDOWN_SECONDS = 300
_workspace_browser_down: dict[str, float] = {}
_workspace_browser_lock = threading.Lock()
WORKSPACE_BROWSER_PORT = 9222


def _workspace_browser_ready(account_id: str) -> bool:
    import time as _time

    with _workspace_browser_lock:
        until = _workspace_browser_down.get(account_id) or 0.0
    return _time.time() >= until


def _mark_workspace_browser_down(account_id: str, reason: str) -> None:
    import time as _time

    with _workspace_browser_lock:
        _workspace_browser_down[account_id] = (
            _time.time() + _WORKSPACE_BROWSER_COOLDOWN_SECONDS
        )
    logger.warning(
        "工作区浏览器不可用，%ss 内回退云端浏览器 account=%s: %s",
        _WORKSPACE_BROWSER_COOLDOWN_SECONDS,
        account_id[:8],
        reason,
    )

# 只有强信号才判定 Captcha，避免把普通页面里提到 captcha 的文案误判。
_CAPTCHA_STRONG_MARKERS = (
    "captcha verification failed",
    "cf-chl",
    "verify you are human",
    "人机验证",
)
_CAPTCHA_SOFT_MARKERS = ("turnstile", "challenges.cloudflare.com")
# 不能把 "challenge" 当作失败标记：软信号 "challenges.cloudflare.com" 自身就含该词，
# 会让「正常加载 Turnstile 组件」的页面被误判成拦截。
_CAPTCHA_FAILURE_MARKERS = (
    "failed",
    "content security policy",
    "csp",
    "refused",
    "err_connection",
    "data:,",
    "reset",
)


def _detect_captcha_signal(result: dict[str, Any]) -> bool:
    """从工具结果/控制台/页面文本识别 Cloudflare Turnstile 等验证拦截。"""
    chunks: list[str] = []
    console = result.get("console")
    if isinstance(console, list):
        for item in console:
            if isinstance(item, dict):
                chunks.append(str(item.get("text") or ""))
            else:
                chunks.append(str(item))
    error = str(result.get("error") or "")
    if error:
        chunks.append(error)
    for key in ("text", "elements", "body_text"):
        value = result.get(key)
        if value:
            try:
                chunks.append(json.dumps(value, ensure_ascii=False))
            except Exception:
                chunks.append(str(value))
    haystack = "\n".join(chunks).lower()
    if any(marker in haystack for marker in _CAPTCHA_STRONG_MARKERS):
        return True
    # 单纯加载 Turnstile 资源不算拦截；必须同时出现失败/CSP/重置等证据。
    return any(marker in haystack for marker in _CAPTCHA_SOFT_MARKERS) and any(
        marker in haystack for marker in _CAPTCHA_FAILURE_MARKERS
    )


def _captcha_blocked_result(
    *, session_key: str, url: str, original: dict[str, Any]
) -> dict[str, Any]:
    """验证码拦截：作用域停止（停用本工具），不做任务级 hard_stop。

    为什么不再 hard_stop：验证码是「当前入口需要人工」，不等于任务无法完成。
    模型可能还有合法路径（用户已登录的 Cookie、改用桌面设备、换子页面）。
    任务级硬停会把「需要交接」误判成「彻底失败」。
    """
    return {
        "ok": False,
        "blocked": True,
        "action": str(original.get("action") or ""),
        "session_id": session_key,
        "url": url or str(original.get("url") or ""),
        "title": str(original.get("title") or ""),
        "error_code": "captcha_blocked",
        "retryable": False,
        "error": (
            "站点触发了 Cloudflare Turnstile / 人机验证，当前云端受控浏览器无法完成验证"
            "（Turnstile 脚本可能被 CSP/网络限制拦截，表单提交会被静默重置）。\n"
            "【不要重复填写/提交同一表单】请改用桌面设备或本机 Chrome 完成登录，"
            "或向用户索取 Cookie / API Key / 已登录页面截图；也可以让用户在工作台画面里"
            "手动完成验证后回复「继续」。"
        ),
        "fallback_forbidden": ["os_terminal", "execute_code", "web_extract"],
        "agent_directive": {
            "kind": "stop_tool",
            "stop_tool": "browser_action",
            "reason": "captcha",
            "handoff": "user",
        },
    }


def _action_budget_result(*, session_key: str, action_count: int = 0) -> dict[str, Any]:
    return {
        "ok": False,
        "session_id": session_key,
        "error_code": "browser_action_budget_exceeded",
        "retryable": False,
        "error": (
            f"本轮浏览器操作已达安全上限（{MAX_ACTIONS_PER_RUN} 次，已执行 {action_count} 次），"
            "可能卡在登录/验证码或重复动作循环。"
            "【停止】请检查页面状态；需要登录时请改用桌面设备/本机 Chrome，"
            "或向用户索取 Cookie / API Key。已完成的步骤会保留，可回复「继续」接着做。"
        ),
        "hard_stop": True,
        "fallback_forbidden": ["os_terminal", "execute_code", "web_extract"],
        "agent_directive": {
            "kind": "budget",
            "stop_tool": "browser_action",
            "reason": "action_budget",
        },
    }


def _call_worker(payload: dict[str, Any], *, timeout: int | None = None) -> dict[str, Any]:
    # urllib 超时 = 页面动作超时(ms) + 30s 缓冲，避免动作未完成即被客户端掐断
    effective_timeout = timeout or ((int(payload.get("timeout") or 30000) // 1000) + 30)
    return call_host_worker(
        payload,
        purpose="/browser",
        error_prefix="调用浏览器自动化失败",
        static_url_env="BROWSER_AUTOMATION_URL",
        static_token_env="BROWSER_AUTOMATION_TOKEN",
        unavailable_error=(
            "未找到可用的浏览器自动化连接（当前账号未注册在线设备），"
            "且 BROWSER_AUTOMATION_URL/TOKEN 未配置，浏览器自动化默认关闭"
        ),
        timeout=effective_timeout,
    )


class BrowserActionTool(BaseTool):
    """在受控浏览器环境中执行网页操作。"""

    name: str = "browser_action"
    description: str = (
        "在受控浏览器中打开网页、读取页面内容与可交互元素、点击、填写表单、滚动、"
        "返回、按键、列出图片、读取控制台日志或截图。用于需要动态渲染、登录后页面、"
        "表单操作的网页任务。同一会话内会复用同一个浏览器页面：先 navigate/snapshot "
        "读取页面事实，再用返回的 selector 操作；操作失败时重新 snapshot，不要重复"
        "同一个选择器。"
    )
    args_schema: type[BaseModel] = BrowserActionInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""
    # 本工具实例在本轮内的动作计数（防验证码/登录页死循环）
    action_count: int = 0
    # 执行器在调用前绑定（见 function_call_agent._bind_tool_cancel_token）
    cancel_token: Any = None

    def _effective_session_key(self) -> str:
        raw = self.session_id or self.device_id or self.requester or "default"
        return str(raw).strip()[:200] or "default"

    def _cancel_worker(self, session_key: str) -> None:
        try:
            _call_worker(
                {
                    "action": "cancel",
                    "session_id": session_key,
                    "requester": self.requester,
                    "device_id": self.device_id,
                },
                timeout=5,
            )
        except Exception:
            logger.warning(
                "停止浏览器会话失败（会话可能已结束）: %s", session_key, exc_info=True
            )

    # ── 登录态（P0，2026-12-10）──────────────────────────────────────
    # ── 工作区模式（P2，2026-12-10）──────────────────────────────────
    def _workspace_service(self):
        """返回可用的工作区服务；未启用/非会员/冷却中返回 None。

        这里只判「能力是否可用」，会员校验仍由 AgentWorkspaceService 负责
        （单一权威），避免两处口径分叉。
        """
        account_id = _normalize_text(self.requester)
        if not account_id:
            return None
        if not _workspace_browser_ready(account_id):
            return None
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            cfg = GlobalControlConfigService.get_agent_workspace()
            if not cfg.get("enabled") or not cfg.get("browser_in_workspace", True):
                return None
        except Exception:
            return None
        try:
            from internal.service.agent_workspace_service import AgentWorkspaceService

            return AgentWorkspaceService()
        except Exception:
            return None

    def _workspace_profile_action(self, action: str) -> str | None:
        """工作区模式下 save_login / clear_login 的语义。"""
        service = self._workspace_service()
        if service is None:
            return None
        account_id = _normalize_text(self.requester)
        try:
            status = service.status(account_id)
        except Exception:
            return None
        if not status.get("has_workspace") or status.get("status") not in {
            "running",
            "stopped",
        }:
            return None
        if action == "save_login":
            return json.dumps(
                {
                    "ok": True,
                    "workspace": True,
                    "message": (
                        "工作区浏览器的登录态已自动保存在持久卷 "
                        "/work/.browser-profile，无需单独保存"
                    ),
                },
                ensure_ascii=False,
            )
        try:
            result = service.exec(
                account_id,
                command="rm -rf /work/.browser-profile && echo cleared",
                timeout_seconds=30,
            )
        except Exception as exc:  # noqa: BLE001
            return json.dumps(
                {"ok": False, "workspace": True, "error": f"清除失败：{exc}"},
                ensure_ascii=False,
            )
        ok = result.get("exit_code") == 0 and "cleared" in result.get("stdout", "")
        return json.dumps(
            {
                "ok": ok,
                "workspace": True,
                "message": "已清除工作区浏览器的登录态" if ok else "清除失败",
            },
            ensure_ascii=False,
        )

    def _try_workspace_browser(self, payload: dict) -> dict | None:
        """尝试在工作区容器内执行浏览器动作；不可用时返回 None（降级 P0）。"""
        service = self._workspace_service()
        if service is None:
            return None
        account_id = _normalize_text(self.requester)
        try:
            status = service.status(account_id)
        except Exception:
            return None
        if not status.get("has_workspace") or status.get("status") not in {
            "running",
            "stopped",
        }:
            return None

        bridge_payload = {
            "action": payload.get("action") or "navigate",
            "url": payload.get("url") or "",
            "selector": payload.get("selector") or "",
            "text": payload.get("text") or "",
            "timeout_ms": min(int(payload.get("timeout") or 30000), 60000),
            "seconds": max(0.0, min(int(payload.get("wait_ms") or 0) / 1000.0, 30.0))
            or 1.0,
            "path": payload.get("path") or "",
        }
        import base64

        encoded = base64.b64encode(
            json.dumps(bridge_payload, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        # 经 daemon 的 exec 通道访问容器内 127.0.0.1，不需要端口映射。
        # base64 传输避开 JSON 里引号与 shell 的相互转义。
        command = (
            f"printf %s '{encoded}' | base64 -d | "
            f"curl -s -m 90 -X POST http://127.0.0.1:{WORKSPACE_BROWSER_PORT}/act "
            "-H 'Content-Type: application/json' --data-binary @-"
        )
        try:
            result = service.exec(account_id, command=command, timeout_seconds=120)
        except Exception as exc:  # noqa: BLE001 - 任何失败都降级，不打断用户
            _mark_workspace_browser_down(account_id, f"exec 失败：{exc}")
            return None
        if result.get("exit_code") != 0 or not str(result.get("stdout") or "").strip():
            _mark_workspace_browser_down(
                account_id,
                f"桥无响应 exit={result.get('exit_code')} err={str(result.get('stderr') or '')[:120]}",
            )
            return None
        try:
            data = json.loads(str(result.get("stdout") or ""))
        except Exception:
            _mark_workspace_browser_down(account_id, "桥返回非 JSON（镜像未更新？）")
            return None
        if not isinstance(data, dict):
            _mark_workspace_browser_down(account_id, "桥返回非对象")
            return None
        if data.get("ok") is False and "Connection refused" in str(data.get("error") or ""):
            _mark_workspace_browser_down(account_id, "容器内浏览器桥未启动")
            return None
        # 验证码/人机验证同样是「当前入口需要人工」：作用域停止（与 P0 同口径），
        # 不能因为跑在容器里就绕过这条护栏。
        if _detect_captcha_signal(data):
            return _captcha_blocked_result(
                session_key=_normalize_text(payload.get("session_id") or account_id),
                url=str(data.get("url") or payload.get("url") or ""),
                original={**data, "action": payload.get("action")},
            )
        data["workspace"] = True
        return data

    def _handle_profile_action(self, action: str, session_key: str) -> str:
        """save_login / clear_login：账号级登录态的保存与清除。

        ## 为什么放在工具层而不是 worker

        worker 是无状态 HTTP 服务（可能多副本），profile 存它本地会丢、
        也无法按账号隔离。**加密存储与账号隔离都在主项目侧**
        （`BrowserProfileService` → `browser_profile` 表），worker 只负责
        「导出/注入 storage_state」。

        ## save_login 的流程

        ① 让 worker 导出当前 context 的 `storage_state`
        ② 用 `BrowserProfileService.save()` 加密落库（按 requester=account_id）
        ③ 返回 cookie 数量与保存时间，供 Agent 告知用户「已记住登录」
        """
        account_id = _normalize_text(
            self.requester or self.session_id or self.device_id
        )
        from internal.service.browser_profile_service import BrowserProfileService

        service = BrowserProfileService()

        if action == "clear_login":
            if not account_id:
                return json.dumps(
                    {
                        "ok": False,
                        "action": action,
                        "error": "缺少账号标识，无法清除登录态",
                        "error_code": "no_account",
                    },
                    ensure_ascii=False,
                )
            service.clear(account_id)
            # 顺带让 worker 丢掉「已应用 profile」标记，下次不注入
            try:
                _call_worker(
                    {
                        "action": "clear_profile",
                        "session_id": session_key,
                        "requester": self.requester,
                    },
                    timeout=5,
                )
            except Exception:
                logger.debug("通知 worker 清除 profile 失败（忽略）", exc_info=True)
            return json.dumps(
                {
                    "ok": True,
                    "action": action,
                    "session_id": session_key,
                    "cleared": True,
                    "hint": "已清除保存的登录态，下次操作需要重新登录。",
                },
                ensure_ascii=False,
            )

        # save_login
        if not account_id:
            return json.dumps(
                {
                    "ok": False,
                    "action": action,
                    "error": "缺少账号标识，无法保存登录态",
                    "error_code": "no_account",
                },
                ensure_ascii=False,
            )
        try:
            exported = _call_worker(
                {
                    "action": "save_profile",
                    "session_id": session_key,
                    "requester": self.requester,
                    "device_id": self.device_id,
                },
                timeout=30,
            )
        except Exception as exc:
            logger.warning("导出浏览器登录态失败: %s", exc, exc_info=True)
            return json.dumps(
                {
                    "ok": False,
                    "action": action,
                    "error": f"导出登录态失败：{exc}",
                    "error_code": "worker_error",
                },
                ensure_ascii=False,
            )
        if not isinstance(exported, dict) or not exported.get("ok"):
            return json.dumps(
                {
                    "ok": False,
                    "action": action,
                    "error": str(
                        (exported or {}).get("error")
                        or "当前没有可保存的登录态，请先在页面上完成登录"
                    ),
                    "error_code": str((exported or {}).get("error_code") or "no_state"),
                },
                ensure_ascii=False,
            )
        state = exported.get("storage_state")
        if not isinstance(state, dict) or not state.get("cookies"):
            return json.dumps(
                {
                    "ok": False,
                    "action": action,
                    "error": "当前页面还没有任何登录 cookie，请先完成登录再保存",
                    "error_code": "empty_state",
                },
                ensure_ascii=False,
            )
        saved = service.save(account_id, state)
        return json.dumps(
            {
                "ok": bool(saved),
                "action": action,
                "session_id": session_key,
                "cookie_count": int(exported.get("cookie_count") or 0),
                "saved": bool(saved),
                "hint": (
                    "登录态已保存，之后的操作会自动复用（无需再次登录）。"
                    if saved
                    else "登录态保存失败（服务端存储异常），请稍后重试。"
                ),
            },
            ensure_ascii=False,
        )

    def _inject_profile_state(self, payload: dict[str, Any]) -> None:
        """把账号的登录态注入 payload（worker 新建 context 时应用）。

        只在**真正的页面动作**前注入（navigate/click/...），且：
        - 无 profile 时静默跳过（不影响未登录用户）；
        - 解密失败静默跳过（按未登录处理，不让坏数据阻断操作）；
        - 已存在的 worker 会话不会重复注入（worker 侧按 key 判断）。
        """
        account_id = _normalize_text(
            self.requester or self.session_id or self.device_id
        )
        if not account_id:
            return
        try:
            from internal.service.browser_profile_service import BrowserProfileService

            state = BrowserProfileService().load(account_id)
            if isinstance(state, dict) and state.get("cookies"):
                payload["storage_state"] = state
        except Exception:
            logger.debug("注入浏览器登录态失败（按未登录继续）", exc_info=True)

    def _run(self, **kwargs: Any) -> str:
        session_key = self._effective_session_key()
        cancel_token = self.cancel_token
        if cancel_token is not None and cancel_token.is_cancelled():
            return json.dumps(
                {
                    "ok": False,
                    "cancelled": True,
                    "session_id": session_key,
                    "error": "用户已停止浏览器操作",
                    "error_code": "cancelled",
                },
                ensure_ascii=False,
            )

        # ── 登录态（P0，2026-12-10）────────────────────────────────────
        # 这两个 action 不走「普通页面动作」路径：save_login 要求 worker 导出
        # 当前 storage_state 并落库（加密）；clear_login 删库。
        action_name = _normalize_text(kwargs.get("action") or "navigate").lower()
        if action_name in {"save_login", "clear_login"}:
            workspace_reply = self._workspace_profile_action(action_name)
            if workspace_reply is not None:
                return workspace_reply
            return self._handle_profile_action(action_name, session_key)

        self.action_count += 1
        if self.action_count > MAX_ACTIONS_PER_RUN:
            logger.warning(
                "浏览器动作超预算，强制停止 session=%s count=%s",
                session_key,
                self.action_count,
            )
            return json.dumps(
                _action_budget_result(
                    session_key=session_key, action_count=self.action_count
                ),
                ensure_ascii=False,
            )

        payload = {
            "action": _normalize_text(kwargs.get("action") or "navigate").lower(),
            "url": _normalize_text(kwargs.get("url")),
            "selector": _normalize_text(kwargs.get("selector")),
            "text": str(kwargs.get("text") or ""),
            "wait_ms": int(kwargs.get("wait_ms") or 0),
            "timeout": int(kwargs.get("timeout") or 30000),
            "path": _normalize_text(kwargs.get("path")),
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id),
        }
        # ── 工作区模式（P2）：有常驻工作区时浏览器跑在容器内 ────────────
        workspace_result = self._try_workspace_browser(payload)
        if workspace_result is not None:
            return json.dumps(workspace_result, ensure_ascii=False)

        # 登录态注入（P0）：把该账号加密保存的 storage_state 交给 worker，
        # worker 在新建 context 时应用一次 → 用户登录一次、后续长期复用。
        self._inject_profile_state(payload)

        # 看门狗：用户停止 → 立刻关闭 worker 页面，打断正在 await 的 Playwright 动作。
        stop_watch = threading.Event()
        cancelled = threading.Event()

        def _watch_cancel() -> None:
            while not stop_watch.wait(0.3):
                if cancel_token is None or not cancel_token.is_cancelled():
                    continue
                cancelled.set()
                self._cancel_worker(session_key)
                return

        watchdog = threading.Thread(
            target=_watch_cancel, name="browser-action-cancel", daemon=True
        )
        if cancel_token is not None:
            watchdog.start()
        try:
            result = _call_worker(payload)
        finally:
            stop_watch.set()
            if watchdog.is_alive():
                watchdog.join(timeout=1)

        if cancelled.is_set() or (
            cancel_token is not None and cancel_token.is_cancelled()
        ):
            result = {
                "ok": False,
                "cancelled": True,
                "session_id": session_key,
                "error": "用户已停止浏览器操作",
                "error_code": "cancelled",
            }

        if not isinstance(result, dict):
            result = {"ok": False, "error": str(result), "session_id": session_key}
        result = annotate_desktop_unavailable(result)
        if not result.get("cancelled") and _detect_captcha_signal(result):
            logger.warning(
                "浏览器命中验证码/人机验证，强制停止 session=%s url=%s",
                session_key,
                payload.get("url"),
            )
            result = _captcha_blocked_result(
                session_key=session_key,
                url=str(result.get("url") or payload.get("url") or ""),
                original=result,
            )
        result.setdefault("session_id", session_key)
        # 瞬时失败（超时/连接重置/5xx）标记 retryable：Agent 循环只对幂等动作
        # （navigate/snapshot/back 等）自动重试，click/type 仍交给模型判断。
        if (
            not result.get("ok")
            and not result.get("cancelled")
            and not result.get("error_code")
        ):
            from internal.core.agent.failure_policy import classify_exception

            failure = classify_exception(
                RuntimeError(str(result.get("error") or "")), source="browser"
            )
            result["error_code"] = failure.code
            result["retryable"] = failure.retryable
        # 预算软提醒：只提示、不打断；行为控制由 Agent 循环守卫负责。
        warning_threshold = int(MAX_ACTIONS_PER_RUN * BUDGET_WARNING_RATIO)
        if self.action_count == warning_threshold and not result.get("blocked"):
            result["budget_warning"] = (
                f"本轮浏览器动作已用 {self.action_count}/{MAX_ACTIONS_PER_RUN}，"
                "请优先收尾并给用户阶段性结论；需要更多步骤可让用户回复「继续」。"
            )
        # 截图只走工作台后端接口，不回灌模型上下文/工具消息（base64 会撑爆上下文，
        # 且页面可能含登录态/隐私内容）。模型需要页面事实时用 snapshot 的 text/elements。
        image_base64 = result.pop("image_base64", None)
        image_data_url = result.pop("image_data_url", None)
        if image_base64 or image_data_url:
            result["image_available"] = True
        # 工具声明「可视化作业面」：右侧工作台据此展示浏览器画面（即使本次动作失败，
        # 用户也能看到当前页面，便于判断登录页/验证码/页面结构）。只有真正拿到了
        # worker 会话（ok 或 session_id）才打开——连接未配置/设备离线时不弹空面板。
        if (
            payload["action"] not in {"cancel", "close"}
            and not result.get("cancelled")
            and self.session_id
            and (result.get("ok") or result.get("session_id"))
        ):
            result.setdefault(
                "workbench",
                {
                    "type": "browser_session",
                    "id": session_key,
                    "title": str(result.get("title") or "浏览器"),
                    "url": str(result.get("url") or payload.get("url") or ""),
                    "device_id": _normalize_text(self.device_id),
                },
            )
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def browser_action(**kwargs: Any) -> BaseTool:
    """工厂函数：返回浏览器自动化工具。"""
    return BrowserActionTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
