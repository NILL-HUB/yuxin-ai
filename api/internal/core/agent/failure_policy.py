"""Agent 失败分类与恢复策略（任务层唯一权威）。

分层职责（不要在本模块之外各写一套判断）：

- **模型网关**（``language_model_service``）：provider 级错误归一、Key/模型兜底。
  它回答「该换哪个模型/Key」。
- **本模块**：任务级语义——这个错误值不值得重试、这次调用是否幂等、该给用户什么
  提示、以及循环守卫的动作签名。它回答「任务该怎么继续或体面结束」。
- **工具**：只报告结构化事实（``retryable`` / ``agent_directive`` / ``hard_stop``），
  不自行决定整个任务是否终止。

设计参考 ZCode 运行时：只重试瞬时错误（rate limit / overload / 5xx / network /
timeout），鉴权、参数、上下文超窗、配额耗尽与用户取消一律不重试；重试带指数退避、
jitter 与 Retry-After；工具失败以 tool_result 回灌模型，而不是结束 turn。
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

FailureKind = Literal[
    "transient",
    "timeout",
    "rate_limit",
    "overloaded",
    "server_error",
    "auth",
    "invalid",
    "context_exceeded",
    "capability_unavailable",
    "blocked",
    "cancelled",
    "unknown",
]
FailureSource = Literal["model", "tool", "network", "runtime", "browser", "policy"]

# 单次工具调用最多重试次数（总尝试 = 1 + 该值）。只对幂等调用生效。
MAX_TOOL_RETRIES = 2
TOOL_RETRY_BASE_MS = 400
TOOL_RETRY_CAP_MS = 2000

# 同一动作签名允许出现的次数：第 N+1 次仍重复时由循环守卫拦截（不执行）。
# 非幂等动作（click/type/publish…）重复基本等于死循环，阈值更严；
# 幂等调用（snapshot/检索）可能被用作轮询，给更宽裕的阈值。
MAX_REPEATED_ACTIONS = 3
MAX_REPEATED_IDEMPOTENT_ACTIONS = 6

_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 529}

_QUOTA_MARKERS = (
    "insufficient_quota",
    "quota_exceeded",
    "exceeded your current quota",
    "credit_balance",
    "余额不足",
    "额度不足",
)
_CONTEXT_MARKERS = (
    "context_length_exceeded",
    "context length",
    "maximum context",
    "too many tokens",
    "context window",
    "上下文长度",
)
_TIMEOUT_MARKERS = ("timeout", "timed out", "deadline exceeded", "etimedout")
_NETWORK_MARKERS = (
    "econnreset",
    "econnrefused",
    "econnaborted",
    "connectionreset",
    "connectionrefused",
    "connectionaborted",
    "connecterror",
    "apiconnectionerror",
    "connection error",
    "network error",
    "connection reset",
    "connection refused",
    "connection aborted",
    "connection closed",
    "network is unreachable",
    "temporary failure in name resolution",
    "nodename nor servname",
    "remote end closed",
    "broken pipe",
    "epipe",
    "网络",
    "连接被重置",
    "连接中断",
)
_RATE_MARKERS = ("rate limit", "rate_limit", "too many requests", "限流", "请求过于频繁")
_OVERLOAD_MARKERS = ("overloaded", "overloaded_error", "engine_overloaded", "服务过载")
_AUTH_MARKERS = (
    "invalid api key",
    "invalid_api_key",
    "authentication",
    "unauthorized",
    "permission denied",
)
_CAPABILITY_MARKERS = (
    "desktop_offline",
    "desktop_unreachable",
    "device_required",
    "未找到可用的桌面",
    "桌面端离线",
    "未配置浏览器",
)
_BLOCKED_MARKERS = ("captcha", "人机验证", "turnstile", "验证码")
_CANCEL_MARKERS = ("cancelled", "canceled", "cancellederror", "用户停止")


@dataclass(frozen=True)
class FailureInfo:
    """一次失败的结构化语义（跨层传递，不包含敏感原文）。"""

    kind: FailureKind
    source: FailureSource
    retryable: bool
    code: str
    user_hint: str
    retry_after_ms: int = 0

    def to_payload(self) -> dict[str, Any]:
        return {
            "error_code": self.code,
            "retryable": self.retryable,
            "failure_kind": self.kind,
        }


_USER_HINTS = {
    "transient": "网络连接出现波动，已尝试自动恢复；如果仍然失败，请稍后再试。",
    "timeout": "本次执行等待超时，已尝试自动恢复；请稍后再试，或把任务拆小。",
    "rate_limit": "模型服务当前请求过多，请稍后再试。",
    "overloaded": "模型服务当前繁忙，请稍后再试。",
    "server_error": "模型服务暂时不可用，已尝试自动恢复；请稍后再试。",
    "auth": "模型凭证或权限失效，请联系管理员检查模型配置。",
    "invalid": "本次请求的参数不被支持，需要调整任务描述或工具输入。",
    "context_exceeded": "本轮上下文过长，请精简任务，或在新会话中继续。",
    "capability_unavailable": "本任务需要的能力当前不可用，请按提示补齐后在设备上重试。",
    "blocked": "页面需要人工验证，自动流程已停止；请在本机完成验证后告诉我继续。",
    "cancelled": "任务已停止。",
    "unknown": "本次执行未成功完成，请稍后重试。",
}


def _error_text(exc: BaseException) -> str:
    parts = [type(exc).__name__, str(exc or "")]
    cause = getattr(exc, "__cause__", None)
    if cause is not None and cause is not exc:
        parts.append(type(cause).__name__)
        parts.append(str(cause or ""))
    return " ".join(part for part in parts if part).lower()[:4000]


def _status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "status", "http_status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int) and 100 <= value <= 599:
        return value
    match = re.search(r"\b(4\d\d|5\d\d)\b", str(exc or ""))
    return int(match.group(1)) if match else None


def extract_retry_after_ms(exc: BaseException) -> int:
    """从异常响应头或文案中提取 Retry-After（毫秒，钳制 0–30s）。"""
    headers = None
    for holder in (exc, getattr(exc, "response", None), getattr(exc, "__cause__", None)):
        candidate = getattr(holder, "headers", None)
        if candidate is not None:
            headers = candidate
            break
    raw_ms = None
    raw_s = None
    if headers is not None:
        try:
            raw_ms = headers.get("retry-after-ms") or headers.get("Retry-After-Ms")
            raw_s = headers.get("retry-after") or headers.get("Retry-After")
        except Exception:
            raw_ms = raw_s = None
    try:
        if raw_ms is not None:
            value = int(float(raw_ms))
            return max(0, min(value, 30_000))
        if raw_s is not None:
            text = str(raw_s).strip()
            if text.isdigit():
                return max(0, min(int(text) * 1000, 30_000))
    except (TypeError, ValueError):
        pass
    match = re.search(r"retry[- ]after[:\s]+(\d+)", _error_text(exc))
    if match:
        return max(0, min(int(match.group(1)) * 1000, 30_000))
    return 0


def classify_exception(
    exc: BaseException,
    *,
    source: FailureSource = "runtime",
) -> FailureInfo:
    """把异常归类为任务层失败语义。"""
    text = _error_text(exc)
    status = _status_code(exc)
    retry_after = extract_retry_after_ms(exc)

    if any(marker in text for marker in _CANCEL_MARKERS):
        kind: FailureKind = "cancelled"
    elif any(marker in text for marker in _CAPABILITY_MARKERS):
        kind = "capability_unavailable"
    elif any(marker in text for marker in _BLOCKED_MARKERS):
        kind = "blocked"
    elif any(marker in text for marker in _CONTEXT_MARKERS):
        kind = "context_exceeded"
    elif any(marker in text for marker in _QUOTA_MARKERS):
        # 配额耗尽重试也不会恢复，必须走换模型/告知用户
        kind = "rate_limit"
        return FailureInfo(
            kind=kind,
            source=source,
            retryable=False,
            code="quota_exhausted",
            user_hint="模型额度已用尽，请联系管理员补充额度或切换模型。",
            retry_after_ms=0,
        )
    elif status in (401, 403) or any(marker in text for marker in _AUTH_MARKERS):
        kind = "auth"
    elif status == 429 or any(marker in text for marker in _RATE_MARKERS):
        kind = "rate_limit"
    elif status == 529 or any(marker in text for marker in _OVERLOAD_MARKERS):
        kind = "overloaded"
    elif status in (408,) or any(marker in text for marker in _TIMEOUT_MARKERS):
        kind = "timeout"
    elif status is not None and 500 <= status <= 599:
        kind = "server_error"
    elif any(marker in text for marker in _NETWORK_MARKERS):
        kind = "transient"
    elif status in (400, 404, 409, 410, 422) or "invalid" in text:
        kind = "invalid"
    else:
        kind = "unknown"

    retryable = kind in {
        "transient",
        "timeout",
        "rate_limit",
        "overloaded",
        "server_error",
        "unknown",
    }
    # unknown 默认允许一次重试（由调用方预算控制），避免把偶发问题直接判死。
    code = {
        "transient": "network_error",
        "timeout": "agent_timeout",
        "rate_limit": "model_rate_limited",
        "overloaded": "model_overloaded",
        "server_error": "model_server_error",
        "auth": "model_auth_failed",
        "invalid": "invalid_request",
        "context_exceeded": "context_exceeded",
        "capability_unavailable": "capability_unavailable",
        "blocked": "blocked",
        "cancelled": "cancelled",
        "unknown": "agent_execution_failed",
    }[kind]
    return FailureInfo(
        kind=kind,
        source=source,
        retryable=retryable,
        code=code,
        user_hint=_USER_HINTS[kind],
        retry_after_ms=retry_after,
    )


def classify_tool_payload(
    payload: Any,
    *,
    tool_name: str = "",
) -> FailureInfo | None:
    """从工具结果（dict 或 JSON 字符串）提取失败语义；成功/无法判断返回 None。"""
    data = payload
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None
    if not isinstance(data, dict):
        return None
    ok = data.get("ok")
    blocked = bool(data.get("blocked")) or str(data.get("error_code") or "") in {
        "captcha_blocked",
    }
    if ok is True and not blocked:
        return None
    if ok is None and not data.get("error") and not data.get("error_code"):
        return None

    error_code = str(data.get("error_code") or "").strip()
    error_text = " ".join(
        str(data.get(key) or "") for key in ("error", "message", "reason", "detail")
    ).strip()
    explicit_retryable = data.get("retryable")
    directive = data.get("agent_directive") if isinstance(data.get("agent_directive"), dict) else {}

    # 工具已经给出明确的错误码：以工具事实为准，避免文本误判。
    if blocked or error_code == "captcha_blocked":
        return FailureInfo(
            kind="blocked",
            source="browser" if "browser" in tool_name else "tool",
            retryable=False,
            code="captcha_blocked",
            user_hint=_USER_HINTS["blocked"],
        )
    if error_code in {"device_required", "desktop_offline", "desktop_unreachable", "browser_not_configured"}:
        return FailureInfo(
            kind="capability_unavailable",
            source="tool",
            retryable=False,
            code=error_code or "capability_unavailable",
            user_hint=_USER_HINTS["capability_unavailable"],
        )
    if error_code in {"browser_action_budget_exceeded"} or directive.get("kind") == "budget":
        return FailureInfo(
            kind="blocked",
            source="tool",
            retryable=False,
            code="action_budget_exceeded",
            user_hint="本轮浏览器操作次数已达安全上限，任务已暂停；已完成的步骤会保留。",
        )

    synthetic = RuntimeError(error_text or error_code or "tool failed")
    info = classify_exception(synthetic, source="tool")
    if isinstance(explicit_retryable, bool):
        info = FailureInfo(
            kind=info.kind,
            source=info.source,
            retryable=explicit_retryable,
            code=error_code or info.code,
            user_hint=info.user_hint,
            retry_after_ms=info.retry_after_ms,
        )
    elif error_code:
        info = FailureInfo(
            kind=info.kind,
            source=info.source,
            retryable=info.retryable,
            code=error_code,
            user_hint=info.user_hint,
            retry_after_ms=info.retry_after_ms,
        )
    return info


def retry_delay_ms(
    attempt: int,
    *,
    base_ms: int = 500,
    cap_ms: int = 3000,
    retry_after_ms: int = 0,
    jitter_ratio: float = 0.2,
) -> int:
    """指数退避 + 抖动；服务端 Retry-After 优先但不超过 30s。

    ``attempt`` 从 1 开始（第 1 次重试前等待 base）。
    """
    attempt = max(1, int(attempt))
    exponential = min(int(base_ms) * (2 ** (attempt - 1)), int(cap_ms))
    if retry_after_ms and retry_after_ms > 0:
        exponential = min(max(int(retry_after_ms), exponential), 30_000)
    jitter = 0.0
    if jitter_ratio > 0:
        jitter = exponential * float(jitter_ratio) * random.random()
    return int(exponential + jitter)


def sleep_before_retry(
    attempt: int,
    *,
    base_ms: int = 500,
    cap_ms: int = 3000,
    retry_after_ms: int = 0,
) -> int:
    """同步退避（异步链路请用 ``async_sleep_before_retry``，可被 task 取消）。"""
    delay = retry_delay_ms(
        attempt, base_ms=base_ms, cap_ms=cap_ms, retry_after_ms=retry_after_ms
    )
    if delay > 0:
        time.sleep(delay / 1000)
    return delay


async def async_sleep_before_retry(
    attempt: int,
    *,
    base_ms: int = 500,
    cap_ms: int = 3000,
    retry_after_ms: int = 0,
) -> int:
    """异步退避；``asyncio.sleep`` 会被上层取消直接打断（停止语义）。"""
    import asyncio

    delay = retry_delay_ms(
        attempt, base_ms=base_ms, cap_ms=cap_ms, retry_after_ms=retry_after_ms
    )
    if delay > 0:
        await asyncio.sleep(delay / 1000)
    return delay


# ---------------------------------------------------------------------------
# 幂等判定：只有「重复执行不会改变外部状态」的调用才允许自动重试。
# ---------------------------------------------------------------------------

_IDEMPOTENT_TOOLS = frozenset(
    {
        "web_search",
        "web_extract",
        "search_knowledge_base",
        "recall_dataset",
        "read_document",
        "read_artifact",
        "os_snapshot",
        "get_weather",
        "http_get",
    }
)

_BROWSER_IDEMPOTENT_ACTIONS = frozenset(
    {
        "navigate",
        "snapshot",
        "screenshot",
        "get_images",
        "console",
        "scroll",
        "wait",
        "back",
        "tabs",
    }
)


def is_polling_tool_call(tool_name: str, args: Any) -> bool:
    """轮询类调用（如 os_terminal 查后台任务）允许重复同一参数。

    循环守卫用于拦截「卡在同一动作」的死循环；但轮询本身就是重复查同一任务，
    不能被当成死循环。只豁免明确的轮询形态，不豁免普通终端执行。
    """
    name = str(tool_name or "").strip()
    if name == "os_terminal" and isinstance(args, dict):
        return bool(str(args.get("task_id") or "").strip())
    return False


def is_idempotent_tool_call(tool_name: str, args: Any) -> bool:
    """该次调用能否安全自动重试（不会重复产生副作用）。"""
    name = str(tool_name or "").strip()
    if name in _IDEMPOTENT_TOOLS:
        return True
    if name == "browser_action":
        action = ""
        if isinstance(args, dict):
            action = str(args.get("action") or "").strip().lower()
        return action in _BROWSER_IDEMPOTENT_ACTIONS
    return False


def action_signature(tool_name: str, args: Any, *, max_length: int = 512) -> str:
    """稳定的动作签名：同一工具 + 同一组参数视为同一动作。"""
    try:
        normalized = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        normalized = str(args)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if len(normalized) > max_length:
        normalized = normalized[:max_length]
    return f"{str(tool_name or '').strip()}:{normalized}"


# ---------------------------------------------------------------------------
# 系统失败叙述识别：失败/交接文本是「执行状态」，不是用户经历或意图。
# ---------------------------------------------------------------------------

# 由本仓库各层生成且会被拼进最终回答的失败/交接句式。记忆写入与首页意图
# 都不得把它们当作用户做过的事（2026-11-02：日记把「未选择设备」写成用户
# 经历，首页意图卡因此显示「因未选择设备中断」）。
SYSTEM_FAILURE_MARKERS: tuple[str, ...] = (
    # 与 desktop_bridge_resolver / function_call_agent 的用户面文案同源：
    # 改文案必须同步这里，否则日记/首页意图会把系统交接句当成用户经历
    # （2026-11-02 历史 bug）。
    "这一轮我先停在这里",
    "这一步需要在你的电脑上执行",
    "没找到可用的本机连接",
    "指定的设备当前不可用",
    "上一次调用被拦截，需要人工处理后才能继续",
    "本轮检索次数已用完",
)


def strip_system_failure_text(text: str) -> str:
    """移除文本中系统生成的失败/交接段落，保留用户目标与真实产出。

    按空行切段：某段命中任意失败标记即整段丢弃（这些句子通常是独立段落，
    不会与用户内容混排）；没有命中时原样返回，避免误删用户自己写的「失败」。
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    blocks = re.split(r"\n\s*\n", raw)
    kept = [
        block
        for block in blocks
        if block.strip() and not any(marker in block for marker in SYSTEM_FAILURE_MARKERS)
    ]
    return "\n\n".join(kept).strip()
