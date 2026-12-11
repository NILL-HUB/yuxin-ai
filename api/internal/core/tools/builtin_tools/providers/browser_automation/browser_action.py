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

import base64
import json
import logging
import mimetypes
import os
import threading
import urllib.parse
import urllib.request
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
        # 多标签（2026-12-12）
        "tabs",
        "close_tab",
    ] = Field(
        "navigate",
        description=(
            "浏览器操作：navigate=打开页面，snapshot=读取页面文本与可交互元素"
            "（含建议选择器），click=点击元素，type=填充输入，scroll=滚动到元素，"
            "back=返回，press=按键（Enter/Escape 等），get_images=列出页面图片，"
            "console=读取页面控制台日志，screenshot=截取当前页面，"
            "save_login=把当前页面的登录态保存下来（之后长期复用），"
            "clear_login=清除已保存的登录态（退出登录），"
            "upload_file=上传文件到页面文件框（工作区用 selector+path，云端用 selector+file_url），"
            "download_file=点击下载并保存（工作区存 /work，云端落文件中心产物），"
            "tabs=列出当前会话的标签页与当前 tab，close_tab=关闭指定标签（需 tab）"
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
    tab: str = Field(
        "",
        description=(
            "标签页 id：navigate 传新 id 会新建标签，传已有 id 则在该标签导航；"
            "其它动作缺省使用 default 标签。可用 tabs 动作查看标签列表。"
        ),
    )
    path: str = Field(
        "",
        description=(
            "upload_file 要上传的容器内文件路径，或 download_file 的保存路径"
            "（必须以 /work/ 开头；仅在工作区模式下有效）"
        ),
    )
    file_url: str = Field(
        "",
        description=(
            "upload_file 的文件来源 URL（http/https，云端/桌面模式）；"
            "文件会先下载到服务端再传给浏览器，单文件上限 20MB。"
            "与 path（工作区 /work）二选一。"
        ),
    )
    file_name: str = Field(
        "",
        description="upload_file 的文件名（可选；默认取 file_url 最后一段）",
    )
    read_only: bool | None = Field(
        None,
        description=(
            "会话级只读策略：true 时拒绝点击/输入/按键/滚动/上传/下载，"
            "仍允许打开、读取、截图；不传则沿用会话已有设置。"
        ),
    )
    allowed_origins: list[str] | None = Field(
        None,
        description=(
            "会话级域名白名单（如 https://example.com）；设置后拒绝导航到白名单外"
            "及在当前白名单外页面执行动作；不传则沿用会话已有设置。"
        ),
    )


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


# 单个 Agent 轮次内的浏览器动作预算：这是**安全网**，不是行为控制。
# 行为控制交给 Agent 循环守卫（同一动作签名重复 3 次即拦截，见 failure_policy）。
# 预算默认 60 次，80% 时返回收尾提醒；到顶才结束本轮，并明确告知可继续。
MAX_ACTIONS_PER_RUN = 60
BUDGET_WARNING_RATIO = 0.8

#: 云端文件互传单次上限（与 worker 的 MAX_TRANSFER_BYTES 同量级）。
MAX_TRANSFER_BYTES = 20 * 1024 * 1024

#: 允许上传时下载的来源（http/https + 公网；SSRF 校验复用 worker 的 _safe_url）。
_UPLOAD_FETCH_TIMEOUT_SECONDS = 30

# ── 工作区模式（P2，2026-12-10）────────────────────────────────────────
# 会员若有常驻工作区，浏览器优先跑在**工作区容器内**：shell 与浏览器共享
# /work，于是「shell 下载 → 浏览器上传」天然成立（P0 的独立 worker 没有共享
# 文件系统，做不到）。
#
# 通道判定、exec 调用与冷却已收敛到 `internal.service.workspace_browser_client`
# （2026-12-11：工作台也需要同一条通道，禁止在这里再复制一份 exec 命令）。
from internal.service import workspace_browser_client as _workspace_browser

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
    """验证码拦截：转入 handoff（人工接管），不结束整个任务。

    2026-12-12：从「作用域停止 + 让用户回复继续」升级为 handoff——
    agent 会创建确认记录并等待，用户在工作台完成验证后点「继续」，
    同一会话自动往下走（见 FunctionCallAgent 的 directive 处理）。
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
            "站点触发了 Cloudflare Turnstile / 人机验证，当前受控浏览器无法自动完成。\n"
            "【不要重复填写/提交同一表单】请在右侧浏览器画面里手动完成验证"
            "（可直接点击画面、输入文字），完成后点「继续」；"
            "也可以改用桌面设备或向用户索取 Cookie / API Key。"
        ),
        "fallback_forbidden": ["os_terminal", "execute_code", "web_extract"],
        "agent_directive": {
            "kind": "handoff",
            "stop_tool": "browser_action",
            "reason": "captcha",
            "handoff": "user",
        },
        "handoff": {
            "reason": "captcha",
            "message": "页面需要人机验证：请在右侧浏览器画面完成验证后点「继续」",
            "session_id": session_key,
            "url": url or str(original.get("url") or ""),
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


def _safe_filename(value: Any, fallback: str = "upload.bin") -> str:
    """清洗文件名：去目录分隔符与 Windows 非法字符，保留中文与扩展名。"""
    raw = str(value or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = "".join(
        ch for ch in raw if ch not in '/\\:*?"<>|' and ord(ch) >= 32
    ).strip()
    return (cleaned or fallback)[:180]


def _download_file_url(file_url: str) -> tuple[bytes, str, str]:
    """从 http/https URL 下载上传源（SSRF/大小校验后返回 bytes/文件名/MIME）。"""
    from scripts.browser_automation_worker import _safe_url

    safe_url = _safe_url(file_url)
    request = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(
        request, timeout=_UPLOAD_FETCH_TIMEOUT_SECONDS
    ) as response:
        length = int(response.headers.get("Content-Length") or 0)
        if length > MAX_TRANSFER_BYTES:
            raise ValueError(
                f"文件超过 {MAX_TRANSFER_BYTES // (1024 * 1024)}MB 限制"
            )
        content = response.read(MAX_TRANSFER_BYTES + 1)
        if len(content) > MAX_TRANSFER_BYTES:
            raise ValueError(
                f"文件超过 {MAX_TRANSFER_BYTES // (1024 * 1024)}MB 限制"
            )
        content_type = (
            str(response.headers.get("Content-Type") or "")
            .split(";")[0]
            .strip()
        )
    filename = _safe_filename(
        os.path.basename(urllib.parse.urlparse(safe_url).path), "upload.bin"
    )
    return content, filename, content_type or "application/octet-stream"


def _save_download_artifact(
    account_id: Any, filename: str, content: bytes, mime_type: str
) -> dict[str, Any]:
    """把浏览器下载内容落文件中心（产物目录），返回可下载信息。"""
    from app.http.module import injector
    from internal.service.file_center_service import FileCenterService

    service = injector.get(FileCenterService)
    result = service.save_generated_asset(
        account_id,
        filename=_safe_filename(filename, "download"),
        content=content,
        mime_type=mime_type or None,
        folder="downloads",
        asset_folder="产物",
    )
    upload_file = result.get("upload_file")
    entry = result.get("entry")
    return {
        "entry_id": str(getattr(entry, "id", "") or ""),
        "upload_file_id": str(getattr(upload_file, "id", "") or ""),
        "name": str(getattr(upload_file, "name", filename) or filename),
        "size": len(content),
        "url": str(result.get("url") or ""),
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
        "同一个选择器。upload_file/download_file：工作区模式用 /work 路径，"
        "云端/桌面用 file_url（≤20MB）上传，下载内容落文件中心产物。"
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

        判定已收敛到 `workspace_browser_client.resolve_target`（单一权威），
        工具与工作台共用；这里保留方法名作为既有单测的注入点。
        """
        account_id = _normalize_text(self.requester)
        if not account_id:
            return None
        return _workspace_browser.resolve_target(account_id)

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

    def _try_workspace_browser(
        self, payload: dict, *, cancel_token: Any = None
    ) -> dict | None:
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

        # 用户点停止：向容器内桥发 cancel（只关当前会话页）。动作本身在
        # service.exec 里阻塞，独立线程发第二个 exec 才能及时打断。
        stop_watch = threading.Event()

        def _watch_cancel() -> None:
            while not stop_watch.wait(0.3):
                if cancel_token is None or not cancel_token.is_cancelled():
                    continue
                _workspace_browser.cancel(
                    account_id, str(payload.get("session_id") or "")
                )
                return

        watchdog = None
        if cancel_token is not None:
            watchdog = threading.Thread(
                target=_watch_cancel,
                name="workspace-browser-cancel",
                daemon=True,
            )
            watchdog.start()
        try:
            data = _workspace_browser.call_with_service(
                service, account_id, payload
            )
        finally:
            stop_watch.set()
            if watchdog is not None and watchdog.is_alive():
                watchdog.join(timeout=1)
        if data is None:
            return None
        if cancel_token is not None and cancel_token.is_cancelled():
            return {
                "ok": False,
                "cancelled": True,
                "session_id": _normalize_text(payload.get("session_id") or account_id),
                "error": "用户已停止浏览器操作",
                "error_code": "cancelled",
            }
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
            "tab": _normalize_text(kwargs.get("tab")),
            "wait_ms": int(kwargs.get("wait_ms") or 0),
            "timeout": int(kwargs.get("timeout") or 30000),
            "path": _normalize_text(kwargs.get("path")),
            "file_url": _normalize_text(kwargs.get("file_url")),
            "file_name": _normalize_text(kwargs.get("file_name")),
            "read_only": kwargs.get("read_only"),
            "allowed_origins": kwargs.get("allowed_origins"),
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id),
        }
        # ── 工作区模式（P2）：有常驻工作区时浏览器跑在容器内 ────────────
        # file_url 上传走「服务端下载 → base64 → 浏览器」的云端通道，不需要
        # /work 共享目录；此时跳过工作区桥，避免桥报缺少 path。
        workspace_result = None
        if not (payload["action"] == "upload_file" and payload.get("file_url")):
            workspace_result = self._try_workspace_browser(
                payload, cancel_token=cancel_token
            )
        if workspace_result is not None:
            # 工作区结果必须走与 P0 相同的后处理：workbench 声明、截图剥离、
            # 取消/错误分类、预算提醒。此前直接 return 导致工作区分支
            # 「画面打不开、截图进上下文、停止无效」（2026-12-11 缺陷）。
            return self._finalize_result(workspace_result, payload, session_key)

        # 云端文件互传（2026-12-12）：不依赖 /work。
        # - 上传：file_url → 服务端下载（SSRF/20MB 校验）→ base64 → worker buffer；
        # - 下载：worker base64 → 文件中心产物，结果只返回 artifact（base64 不进上下文）。
        if payload["action"] == "upload_file":
            if not payload.get("file_url"):
                return json.dumps(
                    {
                        "ok": False,
                        "action": "upload_file",
                        "session_id": session_key,
                        "error": (
                            "云端上传需要 file_url（http/https 文件地址）；"
                            "path（/work）仅工作区模式支持"
                        ),
                        "error_code": "missing_file_source",
                        "retryable": False,
                    },
                    ensure_ascii=False,
                )
            try:
                content, filename, mime_type = _download_file_url(
                    payload["file_url"]
                )
            except Exception as exc:  # noqa: BLE001 - 返回可读错误
                logger.warning("下载上传源失败 url=%s", payload.get("file_url"), exc_info=True)
                return json.dumps(
                    {
                        "ok": False,
                        "action": "upload_file",
                        "session_id": session_key,
                        "error": f"下载上传源失败：{exc}",
                        "error_code": "file_fetch_failed",
                        "retryable": False,
                    },
                    ensure_ascii=False,
                )
            payload = {
                **payload,
                "file_b64": base64.b64encode(content).decode("ascii"),
                "file_name": payload.get("file_name") or filename,
                "file_mime": mime_type,
            }
        if payload["action"] == "download_file":
            result = _call_worker(payload, timeout=120)
            if not isinstance(result, dict):
                result = {"ok": False, "error": str(result)}
            encoded = result.pop("download_b64", None)
            if result.get("ok") and encoded:
                filename = str(result.get("filename") or "download")
                try:
                    content = base64.b64decode(encoded)
                    result["artifact"] = _save_download_artifact(
                        self.requester,
                        filename,
                        content,
                        mimetypes.guess_type(filename)[0]
                        or "application/octet-stream",
                    )
                    result["download_available"] = True
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "下载文件落文件中心失败 name=%s", filename, exc_info=True
                    )
                    result = {
                        **result,
                        "ok": False,
                        "error": f"下载成功但保存到文件中心失败：{exc}",
                        "error_code": "artifact_save_failed",
                    }
            return self._finalize_result(result, payload, session_key)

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

        return self._finalize_result(result, payload, session_key)

    def _finalize_result(
        self, result: Any, payload: dict[str, Any], session_key: str
    ) -> str:
        """P0 / 工作区共用的结果后处理（单一实现）。

        负责：类型归一、桌面不可用标注、验证码作用域停止、session_id 补齐、
        瞬时失败分类、预算提醒、截图剥离、workbench 声明。
        """
        if not isinstance(result, dict):
            result = {"ok": False, "error": str(result), "session_id": session_key}
        result = annotate_desktop_unavailable(result)
        if (
            not result.get("cancelled")
            and result.get("error_code") != "captcha_blocked"
            and _detect_captcha_signal(result)
        ):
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
        # 且页面可能含登录态/隐私内容）。工作区桥返回的字段名是 screenshot_b64，
        # 与 P0 的 image_base64/image_data_url 一并剥离。
        image_base64 = result.pop("image_base64", None)
        image_data_url = result.pop("image_data_url", None)
        screenshot_b64 = result.pop("screenshot_b64", None)
        # 下载内容由文件中心接管：base64 绝不能进模型上下文（会撑爆 token）
        result.pop("download_b64", None)
        if image_base64 or image_data_url or screenshot_b64:
            result["image_available"] = True
        # 工具声明「可视化作业面」：右侧工作台据此展示浏览器画面（即使本次动作失败，
        # 用户也能看到当前页面，便于判断登录页/验证码/页面结构）。只有真正拿到了
        # worker 会话（ok 或 session_id）才打开——连接未配置/设备离线时不弹空面板。
        if (
            payload.get("action") not in {"cancel", "close"}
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
                    "tab": str(result.get("tab") or payload.get("tab") or ""),
                    "device_id": _normalize_text(self.device_id),
                    # 通道：前端据此提示「画面来自工作区/P0」，避免执行面不一致时误解
                    "channel": "workspace" if result.get("workspace") else "host",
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
