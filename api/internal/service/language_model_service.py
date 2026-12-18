import logging
import os
import threading
import time as _time
from uuid import UUID
import tiktoken
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, ClassVar
from copy import deepcopy
from internal.context import current_app, has_app_context
from injector import inject, provider
import httpx
from pydantic import PrivateAttr
from internal.core.language_model import LanguageModelManager
from internal.core.language_model.entities.model_entity import BaseLanguageModel, ModelFeature
from internal.exception import FailException, NotFoundException, ValidateErrorException
from internal.lib.helper import convert_model_to_dict
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


logger = logging.getLogger(__name__)


# 模型级故障冷却（进程内，2026-11-03）：
# 运行时故障转移成功、且切换到**另一个模型**时，把原模型标记为短冷却；下一轮
# 初始选模与候选链都会跳过它，避免「每轮先撞坏模型再切换」的抖动——每次抖动
# 都会让新模型的缓存冷启动并多付一次失败延迟。同模型 Key 轮换不标记（Key 问题
# 不归模型）。冷却表按进程隔离，多 worker 各自学习，不做跨进程共享。
_MODEL_FAILURE_COOLDOWN_SECONDS = 60.0
_model_failure_until: dict[str, float] = {}
_model_failure_lock = threading.Lock()


def _mark_model_failure_cooldown(pool_model_id: str) -> None:
    key = str(pool_model_id or "").strip()
    if not key:
        return
    with _model_failure_lock:
        _model_failure_until[key] = _time.monotonic() + _MODEL_FAILURE_COOLDOWN_SECONDS


def _is_model_in_cooldown(pool_model_id: Any) -> bool:
    key = str(pool_model_id or "").strip()
    if not key:
        return False
    with _model_failure_lock:
        deadline = _model_failure_until.get(key)
        if deadline is None:
            return False
        if deadline <= _time.monotonic():
            _model_failure_until.pop(key, None)
            return False
        return True


# 推理强度 → 请求参数映射。
# 不同供应商/网关的取值集合不同（2026-10-28 实测 + 官方文档核对）：
# - DeepSeek 官方（api.deepseek.com）：reasoning_effort 取 none|low|high|max，
#   其中 none 关闭思考；medium 官方兼容映射为 high，默认 high；
#   另支持 thinking.type=enabled|disabled（extra_body，默认 enabled）。
# - 扩展网关（commandcode / opencode）：off|low|medium|high|xhigh|max；
#   实测 off 使 reasoning_tokens=0、max 为最高档；thinking 字段会被网关忽略。
# - 其他 OpenAI 兼容接口：保守取 low|medium|high，none 移除参数（OpenAI 推理模型无真正关闭档）。
_DEEPSEEK_OFFICIAL_HOSTS = ("api.deepseek.com",)
_DEEPSEEK_EFFORT_MAP = {
    "none": "none",
    "low": "low",
    "medium": "high",  # 官方兼容映射：medium -> high
    "high": "high",
    "max": "max",
}
_EXTENDED_REASONING_GATEWAYS = ("commandcode.ai", "opencode.ai")
_EXTENDED_EFFORT_MAP = {
    "none": "off",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "max": "max",
}
_OPENAI_EFFORT_MAP = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "max": "high",
}


def _model_base_url(target: Any) -> str:
    return str(
        getattr(target, "openai_api_base", None)
        or getattr(target, "base_url", None)
        or ""
    ).lower()


def _set_deepseek_thinking(target: Any, enabled: bool) -> None:
    """DeepSeek 官方：通过 extra_body 设置 thinking.type（关闭思考的标准开关）。

    LangChain 会把 extra_body 合并到请求体顶层；不能放进 model_kwargs
    （那会变成 SDK 的 create() 关键字参数并抛 TypeError）。
    """
    extra_body = dict(getattr(target, "extra_body", None) or {})
    extra_body["thinking"] = {"type": "enabled" if enabled else "disabled"}
    try:
        target.extra_body = extra_body
    except Exception:
        # 非标准实现（测试替身）不支持该字段时忽略
        return


def apply_reasoning_effort(llm: Any, effort: str) -> None:
    """把推理强度写入 LLM 请求参数（**唯一权威入口**）。

    - 仅当模型 features 标注了推理能力（AGENT_THOUGHT）时注入，避免不支持该参数的模型 400；
    - DeepSeek 官方：none→reasoning_effort=none 且 thinking.disabled；medium→high；max→max；
    - 扩展网关：none→off（实测关闭思考）、max→max；
    - 其他 OpenAI 兼容接口：none 移除参数、max→high；
    - 对运行时兜底代理取底层实例写入。
    """
    normalized = str(effort or "").strip().lower()
    if normalized not in {"none", "low", "medium", "high", "max"}:
        return
    features = getattr(llm, "features", None)
    if not isinstance(features, (list, tuple, set)):
        # 测试替身/非标准实现：无能力声明即视为不支持，跳过注入
        return
    if ModelFeature.AGENT_THOUGHT.value not in features:
        return
    target = getattr(llm, "_model", None) or llm
    model_kwargs = getattr(target, "model_kwargs", None)
    if not isinstance(model_kwargs, dict):
        return
    base_url = _model_base_url(target)

    if any(host in base_url for host in _DEEPSEEK_OFFICIAL_HOSTS):
        _set_deepseek_thinking(target, enabled=normalized != "none")
        model_kwargs["reasoning_effort"] = _DEEPSEEK_EFFORT_MAP[normalized]
        return

    extended = any(host in base_url for host in _EXTENDED_REASONING_GATEWAYS)
    if normalized == "none" and not extended:
        model_kwargs.pop("reasoning_effort", None)
        return
    mapping = _EXTENDED_EFFORT_MAP if extended else _OPENAI_EFFORT_MAP
    model_kwargs["reasoning_effort"] = mapping[normalized]



def _estimate_num_tokens_from_messages(messages: Any) -> int:
    """估算消息 token 数：优先 tiktoken cl100k_base，再退化为字符数/4。"""
    try:
        encoding = tiktoken.get_encoding("cl100k_base")
        num_tokens = 0
        for message in messages:
            content = getattr(message, "content", message)
            num_tokens += 4
            if isinstance(content, str):
                num_tokens += len(encoding.encode(content))
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        num_tokens += len(encoding.encode(str(item.get("text", ""))))
        return num_tokens + 2
    except Exception:
        total_chars = 0
        for message in messages:
            content = getattr(message, "content", message)
            if isinstance(content, str):
                total_chars += len(content)
            elif isinstance(content, list):
                total_chars += sum(
                    len(str(item.get("text", "")))
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text"
                )
        return total_chars // 4


@contextmanager
def _ensure_app_context():
    """确保存在 app context，并在**最外层**退出时归还数据库 session。

    历史上这里判断 `current_app._get_current_object() is not None` 来决定是否
    进入上下文，但容器化后该表达式恒为真（全局容器始终存在），函数退化为纯
    no-op 且**从不归还 session**。现直接复用统一辅助
    `internal.lib.runtime_context.app_session_scope`：
    - 进入 app 上下文（容器模式下为 no-op，代价可忽略）
    - 退出时按线程嵌套深度决定是否 `db.session.remove()`

    兼容 Celery / 后台线程 / HTTP 请求线程等所有调用场景。
    """
    from internal.lib.runtime_context import app_session_scope

    with app_session_scope():
        yield

# 数据库未配置模型时的兜底档位（按 tier 升序取第一个 active 模型）
# "2" 对应标准型（原 "standard"）
_DEFAULT_FALLBACK_TIER = "2"

# 供应商网关「会话标识」的取值来源（provider extra_headers 的 {session_id} 占位符）：
# 部分网关要求稳定会话头做路由与提示缓存亲和（如 opencode 的 x-opencode-session，
# 缺失时端点直接 400 MissingSessionID，2026-10-07 实测）。
# 取值按 **APP_ENV 级稳定**（重启不变，避免每次重启丢网关侧缓存亲和；同环境多实例
# 共用同一标识是期望行为——它们访问同一网关与缓存池）。可用 PROVIDER_SESSION_ID 显式覆盖。
_PROVIDER_SESSION_ID = (
    os.getenv("PROVIDER_SESSION_ID", "").strip()
    or f"yujianwo-{os.getenv('APP_ENV') or 'default'}"
)
# 历史软超时常量，已废弃：_build_soft_timeout_model 不再压缩 timeout，
# LLM 死机检测完全由 LLMActivityProbe 活跃探针接管（60s 无 token 产出才判定死机）
_RUNTIME_FALLBACK_SOFT_TIMEOUT_SECONDS = 30.0
_RETRYABLE_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
# 鉴权/模型不存在类错误：不是「请求写错了」，而是**当前模型或 Key 不可用**。
# 必须允许切到同档/同价的其他模型或同模型的其他 Key，否则动态模型池与 Key 池等于失效
# （历史缺陷：401 api_key_expired 被归为不可重试，整轮对话直接失败）。
_FAILOVER_AUTH_STATUS_CODES = {401, 403, 404}
# 400/422 里只有这些语义才视为「模型/Key 不可用」；其余 400（工具 schema、上下文超限等）
# 换模型也无济于事，保持不可重试，避免把请求本身的问题甩给下一个供应商。
_MODEL_UNAVAILABLE_MARKERS = (
    "invalid_api_key",
    "api_key_expired",
    "incorrect api key",
    "invalid api key",
    "api key is invalid",
    "key is invalid",
    "invalid token",
    "token expired",
    "expired api key",
    "model_not_found",
    "model not found",
    "model_not_supported",
    "unsupported model",
    "does not exist",
    "no available channel",
    "no available providers",
    "insufficient_quota",
    "quota exceeded",
    "billing hard limit",
    "account deactivated",
    "not authorized",
    "unauthorized",
    "authentication",
)
_RETRYABLE_EXCEPTION_NAME_PARTS = (
    "Timeout",
    "ConnectionError",
    "ConnectError",
    "TransportError",
    "NetworkError",
    "RemoteProtocolError",
    "ReadError",
    "WriteError",
    "PoolTimeout",
    "InternalServerError",
    "RateLimitError",
    "ServiceUnavailableError",
    "GatewayTimeout",
    "ServerDisconnectedError",
    "APIConnectionError",
    "APITimeoutError",
)
_NON_RETRYABLE_EXCEPTION_NAME_PARTS = (
    "ValidationError",
    "OutputParserException",
    "JSONDecodeError",
    "ValueError",
    "TypeError",
)


def _normalize_model_ref(model_config: dict[str, Any] | None) -> dict[str, str]:
    """提取 provider/model 用于比较模型引用。"""
    normalized_model_config = deepcopy(model_config or {})
    return {
        "provider": str(normalized_model_config.get("provider", "")).strip(),
        "model": str(normalized_model_config.get("model", "")).strip(),
    }


def _uuid_or_none(value: Any) -> UUID | None:
    """把可选的 UUID 字符串转成 UUID；空值/非法值返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return UUID(text)
    except (ValueError, TypeError, AttributeError):
        return None


def _global_control_config(section: str) -> dict:
    """读取 admin 全局控制配置指定 section（读取失败返回空 dict，调用方降级 env）。

    惰性取 injector，避免循环导入与初始化顺序问题。
    """
    try:
        from app.http.module import injector
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        return injector.get(GlobalControlConfigService).get_config(section)
    except Exception:
        pass
    return {}


def _runtime_fallback_config() -> dict:
    """读取 runtime_fallback 的 admin 全局控制配置。

    - ``enabled``：是否启用「同档候选轮换」（默认 True，保持既有行为）；
    - ``retry_attempts``：单模型/Key 运行时重连次数（默认 5）。
    读取失败返回空 dict，调用方降级到环境变量。
    """
    return _global_control_config("runtime_fallback")


def _runtime_retry_attempts() -> int:
    """单模型/Key 的运行时重连次数（admin 全局控制配置 runtime_fallback.retry_attempts
    优先，其次环境变量 RUNTIME_FALLBACK_RETRY_ATTEMPTS，默认 5）。"""
    admin_value = _runtime_fallback_config().get("retry_attempts")
    if admin_value is not None:
        try:
            value = int(admin_value)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    raw = os.getenv("RUNTIME_FALLBACK_RETRY_ATTEMPTS", "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    return 5


def _extract_status_code(exc: Exception) -> int | None:
    """尽量提取运行时错误的状态码。"""
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code

    response = getattr(exc, "response", None)
    if response is not None:
        response_status_code = getattr(response, "status_code", None)
        if isinstance(response_status_code, int):
            return response_status_code

    return None


def _extract_error_text(exc: Exception) -> str:
    """尽量提取错误正文（供应商把 invalid_api_key / model_not_found 写在 body 里）。"""
    parts: list[str] = []
    for attr in ("message", "body", "detail", "error"):
        try:
            value = getattr(exc, attr, None)
        except Exception:
            value = None
        if value:
            parts.append(str(value))
    response = getattr(exc, "response", None)
    if response is not None:
        for attr in ("text", "content"):
            try:
                value = getattr(response, attr, None)
            except Exception:
                value = None
            if value:
                parts.append(str(value))
    try:
        parts.append(str(exc))
    except Exception:
        pass
    return " ".join(parts).lower()[:4000]


def _is_model_unavailable_error(exc: Exception) -> bool:
    """错误正文是否明确指向「模型/Key/额度不可用」（而非请求格式问题）。"""
    text = _extract_error_text(exc)
    return any(marker in text for marker in _MODEL_UNAVAILABLE_MARKERS)


def _is_media_fetch_error(exc: Exception) -> bool:
    """上游因「远程媒体 URL 不可下载」拒绝整轮请求（media_fetch_failed）。

    常见来源：工具产物的私有/过期签名 URL、模型服务无法跨网访问的对象存储。
    这类错误重试同一个模型/Key 不会恢复，剥离媒体后重试才能拿到文本回答。
    """
    text = str(exc).lower()
    return "media_fetch_failed" in text or "could not be downloaded" in text


def _sanitize_media_messages(args: tuple, kwargs: dict):
    """把 messages 中的远程媒体块替换为文本占位。

    返回 ``(new_args, new_kwargs)``；没有可清洗内容时返回 ``None``。
    """
    messages = None
    if args:
        messages = args[0]
        target_key = None
    elif "input" in kwargs:
        messages = kwargs.get("input")
        target_key = "input"
    else:
        return None
    if not isinstance(messages, list):
        return None

    changed = False
    sanitized: list = []
    for message in messages:
        content = getattr(message, "content", None)
        if not isinstance(content, list):
            sanitized.append(message)
            continue
        blocks: list = []
        message_changed = False
        for block in content:
            if isinstance(block, dict) and block.get("type") in (
                "image_url",
                "video_url",
                "input_audio",
            ):
                blocks.append({"type": "text", "text": "[媒体已省略]"})
                message_changed = True
            else:
                blocks.append(block)
        if message_changed:
            changed = True
            try:
                message = message.model_copy(update={"content": blocks})
            except Exception:  # noqa: BLE001 - 非 pydantic 消息保持原样
                pass
        sanitized.append(message)
    if not changed:
        return None
    if target_key:
        new_kwargs = dict(kwargs)
        new_kwargs[target_key] = sanitized
        return args, new_kwargs
    return (sanitized, *args[1:]), kwargs


def _is_immediate_failover_error(exc: Exception) -> bool:
    """是否应立即切换 Key/模型，而不是在当前模型上重试。

    401/403/404 以及明确的 invalid_api_key / model_not_found 不会因为「再试一次」而恢复；
    继续重试只会把用户等待时间放大 N 倍（N=retry_attempts），必须快速失败后交给下一跳。
    """
    status_code = _extract_status_code(exc)
    if status_code in _FAILOVER_AUTH_STATUS_CODES:
        return True
    exception_name = type(exc).__name__
    if any(
        part in exception_name
        for part in ("AuthenticationError", "PermissionDeniedError", "NotFoundError")
    ):
        return True
    return _is_model_unavailable_error(exc)


def _is_retryable_runtime_error(exc: Exception) -> bool:
    """判断 LLM 运行时错误是否允许切换到文本兜底模型。"""
    retryable = getattr(exc, "retryable", None)
    if isinstance(retryable, bool):
        return retryable

    status_code = _extract_status_code(exc)
    if status_code is not None:
        if status_code in _FAILOVER_AUTH_STATUS_CODES:
            return True
        if status_code in _RETRYABLE_STATUS_CODES:
            return True
        if status_code in (400, 422):
            # 400 既可能是「工具 schema 写错」也可能是「Key 过期/模型不存在」。
            # 只有后者值得换模型；前者换谁都一样，保持不可重试。
            if _is_model_unavailable_error(exc):
                return True
            return False
        if 400 <= status_code < 500:
            return False

    exception_name = type(exc).__name__
    if any(
        part in exception_name
        for part in ("AuthenticationError", "PermissionDeniedError", "NotFoundError")
    ):
        return True
    if "BadRequestError" in exception_name:
        return _is_model_unavailable_error(exc)
    if any(part in exception_name for part in _NON_RETRYABLE_EXCEPTION_NAME_PARTS):
        return False
    if any(part in exception_name for part in _RETRYABLE_EXCEPTION_NAME_PARTS):
        return True

    return isinstance(exc, TimeoutError) or isinstance(exc, httpx.TimeoutException)


def _contains_image_input(value: Any, _visited: set[int] | None = None) -> bool:
    """递归判断输入中是否包含图片输入。"""
    if value is None:
        return False

    if _visited is None:
        _visited = set()

    value_id = id(value)
    if value_id in _visited:
        return False
    _visited.add(value_id)

    if isinstance(value, str):
        normalized_value = value.lower()
        return "data:image/" in normalized_value

    if isinstance(value, dict):
        type_value = str(value.get("type", "")).strip().lower()
        if type_value in {"image", "image_url"}:
            return True

        nested_image_url = value.get("image_url")
        if isinstance(nested_image_url, dict):
            if _contains_image_input(nested_image_url, _visited):
                return True
            if nested_image_url.get("url"):
                return True
        elif isinstance(nested_image_url, str) and nested_image_url.strip():
            return True

        if isinstance(value.get("url"), str) and type_value in {"image", "image_url"}:
            return True

        return any(_contains_image_input(item, _visited) for item in value.values())

    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_image_input(item, _visited) for item in value)

    to_messages = getattr(value, "to_messages", None)
    if callable(to_messages):
        try:
            return _contains_image_input(to_messages(), _visited)
        except Exception:
            return False

    messages = getattr(value, "messages", None)
    if messages is not None:
        return _contains_image_input(messages, _visited)

    content = getattr(value, "content", None)
    if content is not None:
        return _contains_image_input(content, _visited)

    additional_kwargs = getattr(value, "additional_kwargs", None)
    if additional_kwargs is not None:
        return _contains_image_input(additional_kwargs, _visited)

    return False


def _build_soft_timeout_model(model: Any, timeout_seconds: float) -> Any:
    """构建禁用重试的模型副本（保留原始 timeout，由 LLMActivityProbe 接管死机检测）。

    历史上此函数会压缩 timeout 到 30s 以实现"快速失败切换兜底"，
    但这会误杀需要长耗时思考的 LLM（如编程 Agent 连续工作数小时）。
    现在仅设置 max_retries=0（不重试），timeout 保留原始值（由 LLM_REQUEST_TIMEOUT 控制），
    死机检测完全交给 LLMActivityProbe 活跃探针（60s 无 token 产出才判定死机）。
    """
    model_fields = getattr(model.__class__, "model_fields", {}) or {}
    update: dict[str, Any] = {}

    if "max_retries" in model_fields or hasattr(model, "max_retries"):
        current_max_retries = getattr(model, "max_retries", None)
        if current_max_retries != 0:
            update["max_retries"] = 0

    if not update:
        return model

    for clone_method_name in ("model_copy", "copy"):
        clone_method = getattr(model, clone_method_name, None)
        if callable(clone_method):
            try:
                return clone_method(update=update)
            except Exception:
                continue

    try:
        cloned_model = deepcopy(model)
        for key, value in update.items():
            setattr(cloned_model, key, value)
        return cloned_model
    except Exception:
        return model


# =========================================================================
# LLM 层统一记账（2026-12-14「记账上移到 LLM 层」）
# =========================================================================
# 口径（用户确认）：
# - 公共 AI 功能只要 billable=True（用户承担），**真实发生的 LLM 用量就必须进账单**，
#   不论调用方是否记得传 account_id；
# - billable=False（系统承担）→ 不扣费、不写用量事件（完全不进计费列表）；
# - 计费与否的唯一判据在 `charge_for_feature` 内部（resource_billing_service.feature_billable
#   读 public_ai_feature_config，改配置即时生效）——**本模块不维护计费名单**。
#
# 这里只做两件事：拿到用量 → 交给唯一扣费入口。account 归属从
# `model_failover_context`（由对话主流程 `AssistantAgentService.chat` 注入）读取。

# 技术性排除清单（**不是计费名单**）：这些 feature 的用量已由其他入口结算，
# 若 LLM 层再记一次会重复扣费/产生重复账单。
_LLM_LAYER_BILLING_EXCLUDED: frozenset[str] = frozenset({
    # entry 级：BillingUsageAggregator 在 run 级结算（含消息级聚合与前端「本次消耗」）
    "assistant_agent",
    "multi_agent",
    "direct_answer",       # 同时有显式 charge（executors/direct_answer_executor.py）
    "voice_s2s",
    # 已有显式 charge_for_feature 调用点（双轨期由调用点结算；见各文件同名 feature_key）
    "assistant_agent_intro",   # assistant_agent_service.py
    "prompt_optimization",     # ai_service.py
    "code_assistant",          # ai_service.py
    "schema_assistant",        # ai_service.py
    "conversation_summary",    # conversation_service.py / context_segment_service.py
    "tag_assignment",          # tag_assignment_service.py
    "rerank_fallback",         # rerank_service.py
    "vision_analyze",          # core/vision/vision_invoke.py
})


def _mark_feature_key(llm: Any, feature_key: str) -> None:
    """给 get_feature_model 返回的 LLM 实例打 feature 标签（记账归属用）。

    用 object.__setattr__ 绕过 pydantic 字段校验（与代理内部对 PrivateAttr 的写法一致）；
    bind_tools / with_structured_output 产生的新代理会继承该标签（见 from_model 与
    _with_transform）。
    """
    if llm is None or not feature_key:
        return
    try:
        object.__setattr__(llm, "_feature_key", str(feature_key))
    except Exception:  # noqa: BLE001 - 打标失败不影响模型使用
        logger.debug("LLM feature 标签写入失败 feature=%s", feature_key, exc_info=True)


def _model_id_of(llm: Any) -> str:
    """取 llm 的模型标识（记账的 model_id 列）。"""
    for attr in ("model_name", "model", "_pool_model_id"):
        value = getattr(llm, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    ref = getattr(llm, "_requested_model_ref", None)
    if isinstance(ref, dict):
        for key in ("model", "model_name", "model_id"):
            value = ref.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _record_llm_feature_usage(llm: Any, usage: Any) -> None:
    """LLM 层统一记账：把一次真实调用的用量交给唯一扣费入口。

    - feature_key 为空（非公共 AI 功能，如 agent 主循环模型）或属于排除清单 → 跳过；
    - 有用户触发上下文且账号存在：用户承担（公共 AI 配置 billable=true 时扣算力）；
    - 平台触发 / 无账号 / billable=false：不扣用户，但仍写平台成本用量事件；
    - 扣费/事件写入失败绝不影响 LLM 调用结果。
    """
    feature_key = str(getattr(llm, "_feature_key", "") or "")
    if not feature_key or feature_key in _LLM_LAYER_BILLING_EXCLUDED:
        return
    try:
        from internal.core.agent.usage_utils import (
            charge_for_feature,
            extract_token_usage,
        )
        from internal.service.credit_service import CreditService
        from internal.service.model_failover_context import get_model_failover_context

        # extract_token_usage 兼容三种形状：AIMessage（response_metadata/usage_metadata）、
        # 原生 Usage 对象、usage dict（stream chunk 的 usage_metadata）。
        normalized = extract_token_usage(usage)
        if not normalized:
            return
        tokens = int(normalized.get("total_tokens") or 0)
        input_tokens = int(normalized.get("prompt_tokens") or 0)
        output_tokens = int(normalized.get("completion_tokens") or 0)
        if tokens <= 0 and (input_tokens + output_tokens) <= 0:
            return
        ctx = get_model_failover_context()
        _ctx_message = getattr(ctx, "message_id", None) if ctx is not None else None
        _ctx_activity = getattr(ctx, "activity_id", None) if ctx is not None else None
        _ctx_trigger = getattr(ctx, "trigger_kind", None) if ctx is not None else None
        with _ensure_app_context():
            charge_for_feature(
                CreditService(),
                getattr(ctx, "account_id", None) if ctx is not None else None,
                feature_key,
                tokens,
                model_id=_model_id_of(llm),
                input_tokens=input_tokens or None,
                output_tokens=output_tokens or None,
                message_id=str(_ctx_message) if _ctx_message else None,
                activity_id=str(_ctx_activity) if _ctx_activity else None,
                trigger_kind=str(_ctx_trigger) if _ctx_trigger else None,
            )
    except Exception:  # noqa: BLE001 - 记账失败不得影响 LLM 调用
        logger.warning("LLM 层记账失败 feature=%s", feature_key, exc_info=True)


class RuntimeFallbackLanguageModelProxy(BaseLanguageModel):
    """给文本模型调用加一层运行时兜底代理（运行时故障转移的**唯一权威入口**）。

    故障转移顺序（成本/档位由近到远）：
    1. 当前模型/Key：可重试错误按 ``_retry_attempts`` 重连；401/403/404/Key 失效等
       **立即失败**（再试一次也不会恢复），直接进入下一跳；
    2. 同模型的其他 Key（Key 池轮换，失败 Key 会被记录并按熔断策略拉闸）；
    3. 同档位同类型 → 同价位 → 其他 active chat 候选模型（由候选 loader 提供）；
    4. 默认兜底模型。
    任一跳成功后**粘性切换**：后续轮次/工具调用直接走可用模型，不再重复撞坏模型。
    发生切换时通过 ``_failure_reporter`` 写 admin 观测（routing_log）并更新 Key 健康度。
    """

    _model: Any = PrivateAttr()
    _primary_model: Any = PrivateAttr()
    _fallback_loader: Callable[[], BaseLanguageModel] = PrivateAttr()
    _fallback_model: BaseLanguageModel | None = PrivateAttr(default=None)
    _candidate_loader: Callable[[], list[Any]] | None = PrivateAttr(default=None)
    _candidate_models: list[Any] = PrivateAttr(default_factory=list)
    _key_variant_loader: Callable[[], list[Any]] | None = PrivateAttr(default=None)
    _key_variants: list[Any] = PrivateAttr(default_factory=list)
    _retry_attempts: int = PrivateAttr(default=1)
    _requested_model_config: dict[str, Any] = PrivateAttr(default_factory=dict)
    _requested_model_ref: dict[str, str] = PrivateAttr(default_factory=dict)
    _effective_model_ref: dict[str, Any] = PrivateAttr(default_factory=dict)
    _credential_key_id: str | None = PrivateAttr(default=None)
    _pool_model_id: str | None = PrivateAttr(default=None)
    _failure_reporter: Callable[[dict[str, Any]], None] | None = PrivateAttr(default=None)
    _runtime_fallback_enabled: bool = PrivateAttr(default=False)

    @classmethod
    def from_model(
        cls,
        model: Any,
        *,
        fallback_loader: Callable[[], BaseLanguageModel],
        requested_model_config: dict[str, Any],
        runtime_fallback_enabled: bool,
        features_source: list[Any] | None = None,
        metadata_source: dict[str, Any] | None = None,
        candidate_loader: Callable[[], list[Any]] | None = None,
        key_variant_loader: Callable[[], list[Any]] | None = None,
        failure_reporter: Callable[[dict[str, Any]], None] | None = None,
        credential_key_id: str | None = None,
        pool_model_id: str | None = None,
        retry_attempts: int = 1,
    ) -> "RuntimeFallbackLanguageModelProxy":
        instance = cls(
            features=list(getattr(model, "features", None) or features_source or []),
            metadata=deepcopy(getattr(model, "metadata", None) or metadata_source or {}),
        )
        object.__setattr__(instance, "_model", model)
        # LLM 层记账归属（2026-12-14）：克隆/包装时继承 feature 标签，
        # 否则 bind_tools / with_structured_output 后的代理会丢失记账归属。
        object.__setattr__(instance, "_feature_key", str(getattr(model, "_feature_key", "") or ""))
        # 仅在启用运行时兜底时才应用软超时（快速失败以触发兜底切换）。
        # 当 runtime_fallback_enabled=False 时保留原始模型超时（如 LLM_REQUEST_TIMEOUT=300s），
        # 避免 30s 软超时误杀深度思考模型（探针 60s 检测间隔 > 30s 软超时，探针尚未触发 httpx 已超时）。
        if runtime_fallback_enabled:
            primary_model = _build_soft_timeout_model(model, _RUNTIME_FALLBACK_SOFT_TIMEOUT_SECONDS)
        else:
            primary_model = model
        object.__setattr__(instance, "_primary_model", primary_model)
        object.__setattr__(instance, "_fallback_loader", fallback_loader)
        object.__setattr__(instance, "_fallback_model", None)
        object.__setattr__(instance, "_candidate_loader", candidate_loader)
        object.__setattr__(instance, "_candidate_models", [])
        object.__setattr__(instance, "_key_variant_loader", key_variant_loader)
        object.__setattr__(instance, "_key_variants", [])
        object.__setattr__(instance, "_failure_reporter", failure_reporter)
        object.__setattr__(instance, "_credential_key_id", credential_key_id)
        object.__setattr__(instance, "_pool_model_id", pool_model_id)
        object.__setattr__(
            instance,
            "_retry_attempts",
            retry_attempts if isinstance(retry_attempts, int) and retry_attempts > 0 else 1,
        )
        object.__setattr__(instance, "_requested_model_config", deepcopy(requested_model_config or {}))
        requested_ref = _normalize_model_ref(requested_model_config)
        object.__setattr__(instance, "_requested_model_ref", requested_ref)
        object.__setattr__(instance, "_effective_model_ref", dict(requested_ref))
        object.__setattr__(instance, "_runtime_fallback_enabled", runtime_fallback_enabled)
        return instance

    def _get_fallback_model(self) -> BaseLanguageModel:
        """延迟加载文本兜底模型。"""
        if self._fallback_model is None:
            object.__setattr__(self, "_fallback_model", self._fallback_loader())
        return self._fallback_model

    def _load_candidates(self) -> list[Any]:
        """懒加载并缓存候选模型实例列表（供本轮调用后续传）。

        候选 loader 返回已实例化的 LLM 列表（同档位/同价位/其他 active chat 模型），
        由 language_model_service 在注入 loader 时完成实例化与故障转移配置。
        """
        if self._candidate_models:
            return self._candidate_models
        if self._candidate_loader is None:
            return []
        try:
            loaded = list(self._candidate_loader() or [])
        except Exception:
            logger.warning("加载同档候选模型失败，跳过候选轮换", exc_info=True)
            loaded = []
        object.__setattr__(self, "_candidate_models", loaded)
        return loaded

    def _load_key_variants(self) -> list[Any]:
        """懒加载并缓存「同模型的其他 Key」实例列表（Key 池轮换）。"""
        if self._key_variants:
            return self._key_variants
        if self._key_variant_loader is None:
            return []
        try:
            loaded = list(self._key_variant_loader() or [])
        except Exception:
            logger.warning("加载同模型其他 Key 失败，跳过 Key 轮换", exc_info=True)
            loaded = []
        object.__setattr__(self, "_key_variants", loaded)
        return loaded

    def _can_fallback(self, input_value: Any, exc: Exception) -> bool:
        if not self._runtime_fallback_enabled:
            return False
        if _contains_image_input(input_value):
            return False
        return _is_retryable_runtime_error(exc)

    @staticmethod
    def _retry_wait_ms(exc: Exception, attempt_index: int) -> int:
        """重试前的退避毫秒（指数 + jitter，服务端 Retry-After 优先）。"""
        from internal.core.agent.failure_policy import (
            extract_retry_after_ms,
            retry_delay_ms,
        )

        return retry_delay_ms(
            attempt_index + 1,
            base_ms=400,
            cap_ms=1500,
            retry_after_ms=extract_retry_after_ms(exc),
        )

    def _wait_before_retry(self, exc: Exception, attempt_index: int) -> int:
        """同步链路的退避（异步链路用 ``_await_before_retry``，可被取消打断）。"""
        if attempt_index + 1 >= self._retry_attempts:
            return 0
        delay_ms = self._retry_wait_ms(exc, attempt_index)
        if delay_ms > 0:
            logger.warning(
                "LLM 重试退避 %sms（第 %d/%d 次）: %s",
                delay_ms,
                attempt_index + 1,
                self._retry_attempts,
                type(exc).__name__,
            )
            self._notify_retry(exc, attempt_index, delay_ms)
            _time.sleep(delay_ms / 1000)
        return delay_ms

    async def _await_before_retry(self, exc: Exception, attempt_index: int) -> int:
        """异步链路的退避；``asyncio.sleep`` 会被上层取消立即打断（停止语义）。"""
        import asyncio

        if attempt_index + 1 >= self._retry_attempts:
            return 0
        delay_ms = self._retry_wait_ms(exc, attempt_index)
        if delay_ms > 0:
            logger.warning(
                "LLM 重试退避 %sms（第 %d/%d 次）: %s",
                delay_ms,
                attempt_index + 1,
                self._retry_attempts,
                type(exc).__name__,
            )
            self._notify_retry(exc, attempt_index, delay_ms)
            await asyncio.sleep(delay_ms / 1000)
        return delay_ms

    def _notify_retry(self, exc: Exception, attempt_index: int, delay_ms: int) -> None:
        """把「即将重试」推给 Agent 的可观测层（无发布器时静默）。"""
        try:
            from internal.core.agent.failure_policy import classify_exception
            from internal.core.agent.retry_notifier import notify_retry

            notify_retry(
                attempt=attempt_index + 1,
                max_attempts=self._retry_attempts,
                delay_ms=delay_ms,
                reason=classify_exception(exc).kind,
            )
        except Exception:
            logger.debug("发送模型重试可见事件失败（忽略）", exc_info=True)

    @staticmethod
    def _model_descriptor(model: Any) -> dict[str, Any]:
        """提取模型/Key 的可观测标识（写入 routing_log 的 attempt 列表）。"""
        if isinstance(model, RuntimeFallbackLanguageModelProxy):
            ref = dict(getattr(model, "_requested_model_ref", {}) or {})
            ref["key_id"] = getattr(model, "_credential_key_id", None)
            ref["pool_model_id"] = getattr(model, "_pool_model_id", None)
            return ref
        model_name = getattr(model, "model_name", None)
        if not model_name:
            model_name = getattr(model, "model", None)
        return {
            "provider": str(getattr(model, "provider", "") or ""),
            "model": str(model_name or ""),
            "key_id": None,
            "pool_model_id": None,
        }

    def _describe_attempt_model(self, model: Any) -> dict[str, Any]:
        """主模型是裸 LLM（代理内部对象），必须用代理记录的请求/生效引用描述。

        否则 401 尝试会被记成 provider/model/key 全空，Key 池也无法据此熔断
        （2026-10-22 E2E 实测：routing_log 有 fallback 记录但 failed_key_ids 为空）。
        """
        if model is object.__getattribute__(self, "_primary_model"):
            ref = dict(self._effective_model_ref or self._requested_model_ref)
            ref["key_id"] = self._credential_key_id
            ref["pool_model_id"] = self._pool_model_id
            return ref
        return self._model_descriptor(model)

    def _record_failure(
        self,
        attempts: list[dict[str, Any]],
        stage: str,
        model: Any,
        exc: Exception,
        *,
        retries: int = 1,
    ) -> None:
        descriptor = self._describe_attempt_model(model)
        status_code = _extract_status_code(exc)
        error_info = {
            "stage": stage,
            **descriptor,
            "error_type": type(exc).__name__,
            "status_code": status_code,
            "message": _extract_error_text(exc)[:300],
            "immediate": _is_immediate_failover_error(exc),
        }
        # 同一模型/Key 的重连合并成一条，保留最后一次错误与重连次数，避免 JSON 膨胀。
        for existing in reversed(attempts):
            if (
                not existing.get("success")
                and existing.get("stage") == stage
                and existing.get("provider") == descriptor.get("provider")
                and existing.get("model") == descriptor.get("model")
                and existing.get("key_id") == descriptor.get("key_id")
            ):
                existing.update(error_info)
                existing["retries"] = int(existing.get("retries") or 1) + retries
                return
        attempts.append({**error_info, "retries": retries})

    def _promote_model(self, model: Any) -> None:
        """粘性切换：把成功的 Key/候选模型提升为主模型，后续轮次不再撞坏模型。"""
        descriptor = self._model_descriptor(model)
        previous_pool_model_id = self._pool_model_id
        next_pool_model_id = descriptor.get("pool_model_id")
        # 跨模型切换才标记原模型冷却；同模型 Key 轮换不标记（Key 问题不归模型）。
        if previous_pool_model_id and str(previous_pool_model_id) != str(next_pool_model_id or ""):
            _mark_model_failure_cooldown(str(previous_pool_model_id))
        raw_model = model
        if isinstance(model, RuntimeFallbackLanguageModelProxy):
            raw_model = object.__getattribute__(model, "_primary_model") or model
        if self._runtime_fallback_enabled:
            raw_model = _build_soft_timeout_model(
                raw_model, _RUNTIME_FALLBACK_SOFT_TIMEOUT_SECONDS
            )
        object.__setattr__(self, "_primary_model", raw_model)
        object.__setattr__(self, "_effective_model_ref", descriptor)
        object.__setattr__(self, "_credential_key_id", descriptor.get("key_id"))
        object.__setattr__(self, "_pool_model_id", descriptor.get("pool_model_id"))

    def _report_failover(
        self,
        attempts: list[dict[str, Any]],
        *,
        outcome: str,
        effective_model: Any,
        started_at: float,
    ) -> None:
        if not attempts:
            return
        reporter = self._failure_reporter
        if reporter is None:
            return
        effective = self._describe_attempt_model(effective_model) if effective_model is not None else {}
        event = {
            "outcome": outcome,
            "requested": dict(self._requested_model_ref),
            "effective": effective,
            "attempts": list(attempts),
            "latency_ms": max(0, int((_time.perf_counter() - started_at) * 1000)),
        }
        try:
            reporter(event)
        except Exception:
            logger.warning("记录模型故障转移失败（不影响业务调用）", exc_info=True)

    def _wrap_loader_with_transform(
        self,
        base_loader: Callable[[], list[Any]] | None,
        method_name: str,
        args: tuple,
        kwargs: dict,
    ) -> Callable[[], list[Any]] | None:
        """给候选/Key 变体套上与主模型相同的绑定变换（bind_tools / 结构化输出）。

        为什么必须做：`bind_tools` / `with_structured_output` 是**模型级**变换，
        若只变换主模型、候选仍按裸 `invoke` 调用，故障转移后工具定义/结构化解析器
        会静默丢失——用户看到「换了模型但 Agent 不会调工具了」。
        """
        if base_loader is None:
            return None

        def _loader() -> list[Any]:
            loaded: list[Any] = []
            for candidate in base_loader() or []:
                try:
                    if isinstance(candidate, RuntimeFallbackLanguageModelProxy):
                        raw = object.__getattribute__(candidate, "_primary_model") or candidate
                        requested_config = deepcopy(candidate._requested_model_config or {})
                        features = list(candidate.features or [])
                        metadata = dict(candidate.metadata or {})
                        key_id = candidate._credential_key_id
                        pool_id = candidate._pool_model_id
                    else:
                        raw = candidate
                        requested_config = deepcopy(self._requested_model_config or {})
                        features = list(self.features or [])
                        metadata = dict(self.metadata or {})
                        key_id = None
                        pool_id = None
                    transformed = getattr(raw, method_name)(*args, **kwargs)
                    loaded.append(
                        RuntimeFallbackLanguageModelProxy.from_model(
                            transformed,
                            fallback_loader=self._fallback_loader,
                            requested_model_config=requested_config,
                            runtime_fallback_enabled=False,
                            features_source=features,
                            metadata_source=metadata,
                            credential_key_id=key_id,
                            pool_model_id=pool_id,
                        )
                    )
                except Exception:
                    logger.warning(
                        "对候选模型应用 %s 失败，跳过该候选",
                        method_name,
                        exc_info=True,
                    )
                    continue
            return loaded

        return _loader

    def _with_transform(self, method_name: str, *args, **kwargs) -> Any:
        """把 bind/bind_tools/with_structured_output 同时应用到主模型与候选。"""
        if not self._runtime_fallback_enabled:
            # 候选/Key 变体代理不承担兜底，保持原类型语义（只做变换，不再包装）。
            return getattr(self._primary_model, method_name)(*args, **kwargs)
        transformed_primary = getattr(self._primary_model, method_name)(*args, **kwargs)
        wrapped = RuntimeFallbackLanguageModelProxy.from_model(
            transformed_primary,
            fallback_loader=self._fallback_loader,
            requested_model_config=self._requested_model_config,
            runtime_fallback_enabled=self._runtime_fallback_enabled,
            features_source=list(self.features or []),
            metadata_source=dict(self.metadata or {}),
            candidate_loader=self._wrap_loader_with_transform(
                self._candidate_loader, method_name, args, kwargs
            ),
            key_variant_loader=self._wrap_loader_with_transform(
                self._key_variant_loader, method_name, args, kwargs
            ),
            failure_reporter=self._failure_reporter,
            credential_key_id=self._credential_key_id,
            pool_model_id=self._pool_model_id,
            retry_attempts=self._retry_attempts,
        )
        # 记账归属继承（2026-12-14）：bind_tools / with_structured_output 的产物
        # 是 Runnable，不带 _feature_key，必须从当前代理显式传递。
        _mark_feature_key(wrapped, str(getattr(self, "_feature_key", "") or ""))
        return wrapped

    def apply_temperature(self, value: float) -> None:
        """把 temperature 应用到**被包装的主模型**（代理自身不持有该字段）。

        为什么需要：调用方（如公开 Agent 二次筛选）需要 temperature=0 让路由决策稳定，
        但代理是 pydantic 模型——直接 `proxy.temperature = 0` 会抛
        `"RuntimeFallbackLanguageModelProxy" object has no field "temperature"`，
        且 `hasattr` 判不出（包装对象的 `__getattr__` 对配置键返回 None，
        实测该判断为 True 却赋值必炸）。故由代理自己下沉到主模型，作为唯一入口。
        """
        for attr in ("_primary_model", "_model"):
            inner = getattr(self, attr, None)
            if inner is None:
                continue
            fields = getattr(type(inner), "model_fields", {}) or {}
            if "temperature" not in fields:
                continue
            try:
                inner.temperature = value
            except Exception:
                logger.warning("设置模型 temperature 失败（忽略，不影响调用）", exc_info=True)
            return

    def _call_method_with_fallback(self, method_name: str, *args, **kwargs):
        """invoke/generate_prompt 类调用的唯一入口：执行兜底链并统一记账。

        记账在**出口统一做一次**（2026-12-14「记账上移到 LLM 层」）：
        只要 llm 来自 get_feature_model()（带 _feature_key）且 billable=True，
        真实用量就进账单；调用方无需再逐个记得传 account_id。
        """
        result = self._call_method_with_fallback_impl(method_name, *args, **kwargs)
        _record_llm_feature_usage(self, result)
        return result

    def _call_method_with_fallback_impl(self, method_name: str, *args, **kwargs):
        input_value = args[0] if args else kwargs.get("input")
        attempts: list[dict[str, Any]] = []
        started_at = _time.perf_counter()
        # 1) 当前模型/Key 按预算重连；鉴权/模型不存在类错误立即跳下一跳
        for attempt_index in range(self._retry_attempts):
            try:
                method = getattr(object.__getattribute__(self, "_primary_model"), method_name)
                result = method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    if attempts:
                        self._record_failure(attempts, "primary", self._primary_model, exc)
                        self._report_failover(
                            attempts,
                            outcome="failed",
                            effective_model=None,
                            started_at=started_at,
                        )
                    raise
                self._record_failure(attempts, "primary", self._primary_model, exc)
                logger.warning(
                    "LLM 运行时%s失败（第 %d/%d 次），尝试 Key/同档候选/默认兜底: requested=%s error=%s",
                    method_name,
                    attempt_index + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
                if _is_immediate_failover_error(exc):
                    break
                self._wait_before_retry(exc, attempt_index)
            else:
                if attempts:
                    self._report_failover(
                        attempts,
                        outcome="recovered",
                        effective_model=self._primary_model,
                        started_at=started_at,
                    )
                return result
        # 2) 同模型的其他 Key（Key 池轮换）
        for key_model in self._load_key_variants():
            try:
                key_method = getattr(key_model, method_name)
                result = key_method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "key_rotation", key_model, exc)
                logger.warning(
                    "同模型其他 Key 调用%s失败，尝试下一个 Key/候选模型: model=%s error=%s",
                    method_name,
                    self._model_descriptor(key_model),
                    exc,
                )
                continue
            self._promote_model(key_model)
            self._report_failover(
                attempts, outcome="recovered", effective_model=key_model, started_at=started_at
            )
            return result
        # 3) 同档/同价/其他 active chat 候选模型轮换
        for candidate in self._load_candidates():
            try:
                candidate_method = getattr(candidate, method_name)
                result = candidate_method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "model_candidate", candidate, exc)
                logger.warning(
                    "候选模型调用%s失败，尝试下一个候选/默认兜底: candidate=%s error=%s",
                    method_name,
                    self._model_descriptor(candidate),
                    exc,
                )
                continue
            self._promote_model(candidate)
            self._report_failover(
                attempts, outcome="recovered", effective_model=candidate, started_at=started_at
            )
            return result
        # 4) 候选耗尽后回退默认模型
        fallback_model = None
        try:
            fallback_model = self._get_fallback_model()
            fallback_method = getattr(fallback_model, method_name)
            result = fallback_method(*args, **kwargs)
        except Exception as exc:
            self._record_failure(attempts, "default_fallback", fallback_model, exc)
            self._report_failover(
                attempts, outcome="failed", effective_model=None, started_at=started_at
            )
            raise
        self._promote_model(fallback_model)
        self._report_failover(
            attempts, outcome="recovered", effective_model=fallback_model, started_at=started_at
        )
        return result

    async def _acall_method_with_fallback(self, method_name: str, *args, **kwargs):
        """async 版 invoke 类调用的唯一入口：执行兜底链并统一记账。"""
        result = await self._acall_method_with_fallback_impl(method_name, *args, **kwargs)
        _record_llm_feature_usage(self, result)
        return result

    async def _acall_method_with_fallback_impl(self, method_name: str, *args, **kwargs):
        input_value = args[0] if args else kwargs.get("input")
        attempts: list[dict[str, Any]] = []
        started_at = _time.perf_counter()
        # 1) 当前模型/Key 按预算重连；鉴权/模型不存在类错误立即跳下一跳
        for attempt_index in range(self._retry_attempts):
            try:
                method = getattr(object.__getattribute__(self, "_primary_model"), method_name)
                result = await method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    if attempts:
                        self._record_failure(attempts, "primary", self._primary_model, exc)
                        self._report_failover(
                            attempts,
                            outcome="failed",
                            effective_model=None,
                            started_at=started_at,
                        )
                    raise
                self._record_failure(attempts, "primary", self._primary_model, exc)
                logger.warning(
                    "LLM 运行时%s失败（第 %d/%d 次），尝试 Key/同档候选/默认兜底: requested=%s error=%s",
                    method_name,
                    attempt_index + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
                if _is_immediate_failover_error(exc):
                    break
                await self._await_before_retry(exc, attempt_index)
            else:
                if attempts:
                    self._report_failover(
                        attempts,
                        outcome="recovered",
                        effective_model=self._primary_model,
                        started_at=started_at,
                    )
                return result
        # 2) 同模型的其他 Key（Key 池轮换）
        for key_model in self._load_key_variants():
            try:
                key_method = getattr(key_model, method_name)
                result = await key_method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "key_rotation", key_model, exc)
                logger.warning(
                    "同模型其他 Key 调用%s失败，尝试下一个 Key/候选模型: model=%s error=%s",
                    method_name,
                    self._model_descriptor(key_model),
                    exc,
                )
                continue
            self._promote_model(key_model)
            self._report_failover(
                attempts, outcome="recovered", effective_model=key_model, started_at=started_at
            )
            return result
        # 3) 同档/同价/其他 active chat 候选模型轮换
        for candidate in self._load_candidates():
            try:
                candidate_method = getattr(candidate, method_name)
                result = await candidate_method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "model_candidate", candidate, exc)
                logger.warning(
                    "候选模型调用%s失败，尝试下一个候选/默认兜底: candidate=%s error=%s",
                    method_name,
                    self._model_descriptor(candidate),
                    exc,
                )
                continue
            self._promote_model(candidate)
            self._report_failover(
                attempts, outcome="recovered", effective_model=candidate, started_at=started_at
            )
            return result
        # 4) 候选耗尽后回退默认模型
        fallback_model = None
        try:
            fallback_model = self._get_fallback_model()
            fallback_method = getattr(fallback_model, method_name)
            result = await fallback_method(*args, **kwargs)
        except Exception as exc:
            self._record_failure(attempts, "default_fallback", fallback_model, exc)
            self._report_failover(
                attempts, outcome="failed", effective_model=None, started_at=started_at
            )
            raise
        self._promote_model(fallback_model)
        self._report_failover(
            attempts, outcome="recovered", effective_model=fallback_model, started_at=started_at
        )
        return result

    def invoke(self, *args, **kwargs):
        return self._call_method_with_fallback("invoke", *args, **kwargs)

    def stream(self, *args, **kwargs):
        """流式调用的唯一入口：透传 chunk，旁路采集真实 usage 并统一记账。

        usage 通常只出现在最后一个 chunk（LangChain 约定）；这里记录最近一次出现的
        usage，流结束（或生成器被关闭）时交给 charge_for_feature（动态闸门在其内部）。
        """
        pending_usage = None
        try:
            for chunk in self._stream_impl(*args, **kwargs):
                usage_meta = getattr(chunk, "usage_metadata", None)
                if usage_meta:
                    pending_usage = usage_meta
                yield chunk
        finally:
            if pending_usage is not None:
                _record_llm_feature_usage(self, pending_usage)

    def _stream_impl(self, *args, **kwargs):
        input_value = args[0] if args else kwargs.get("input")
        attempts: list[dict[str, Any]] = []
        started_at = _time.perf_counter()
        # 1) 当前模型/Key 按预算重连（仅在完全未产出 chunk 时切换，避免重复推送）
        for attempt_index in range(self._retry_attempts):
            yielded_any_chunk = False
            try:
                for chunk in object.__getattribute__(self, "_primary_model").stream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
            except Exception as exc:
                if yielded_any_chunk:
                    self._record_failure(attempts, "primary", self._primary_model, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    if attempts:
                        self._record_failure(attempts, "primary", self._primary_model, exc)
                        self._report_failover(
                            attempts, outcome="failed", effective_model=None, started_at=started_at
                        )
                    raise
                self._record_failure(attempts, "primary", self._primary_model, exc)
                logger.warning(
                    "LLM 运行时stream失败（第 %d/%d 次），尝试 Key/同档候选/默认兜底: requested=%s error=%s",
                    attempt_index + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
                if _is_immediate_failover_error(exc):
                    break
                self._wait_before_retry(exc, attempt_index)
            else:
                if attempts:
                    self._report_failover(
                        attempts,
                        outcome="recovered",
                        effective_model=self._primary_model,
                        started_at=started_at,
                    )
                return
        # 2) 同模型的其他 Key（Key 池轮换）
        for key_model in self._load_key_variants():
            yielded_any_chunk = False
            try:
                for chunk in key_model.stream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
            except Exception as exc:
                if yielded_any_chunk:
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "key_rotation", key_model, exc)
                logger.warning(
                    "同模型其他 Key 调用stream失败，尝试下一个 Key/候选模型: model=%s error=%s",
                    self._model_descriptor(key_model),
                    exc,
                )
                continue
            self._promote_model(key_model)
            self._report_failover(
                attempts, outcome="recovered", effective_model=key_model, started_at=started_at
            )
            return
        # 3) 同档/同价/其他 active chat 候选模型轮换
        for candidate in self._load_candidates():
            yielded_any_chunk = False
            try:
                for chunk in candidate.stream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
            except Exception as exc:
                if yielded_any_chunk:
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "model_candidate", candidate, exc)
                logger.warning(
                    "候选模型调用stream失败，尝试下一个候选/默认兜底: candidate=%s error=%s",
                    self._model_descriptor(candidate),
                    exc,
                )
                continue
            self._promote_model(candidate)
            self._report_failover(
                attempts, outcome="recovered", effective_model=candidate, started_at=started_at
            )
            return
        # 4) 候选耗尽后回退默认模型
        fallback_model = None
        yielded_any_chunk = False
        try:
            fallback_model = self._get_fallback_model()
            for chunk in fallback_model.stream(*args, **kwargs):
                yielded_any_chunk = True
                yield chunk
        except Exception as exc:
            self._record_failure(attempts, "default_fallback", fallback_model, exc)
            self._report_failover(
                attempts,
                outcome="failed_partial" if yielded_any_chunk else "failed",
                effective_model=None,
                started_at=started_at,
            )
            raise
        self._promote_model(fallback_model)
        self._report_failover(
            attempts, outcome="recovered", effective_model=fallback_model, started_at=started_at
        )

    def generate_prompt(self, *args, **kwargs):
        return self._call_method_with_fallback("generate_prompt", *args, **kwargs)

    async def agenerate_prompt(self, *args, **kwargs):
        return await self._acall_method_with_fallback("agenerate_prompt", *args, **kwargs)

    async def ainvoke(self, *args, **kwargs):
        return await self._acall_method_with_fallback("ainvoke", *args, **kwargs)

    async def astream(self, *args, **kwargs):
        """async 流式调用的唯一入口：透传 chunk，旁路采集真实 usage 并统一记账。"""
        pending_usage = None
        try:
            async for chunk in self._astream_impl(*args, **kwargs):
                usage_meta = getattr(chunk, "usage_metadata", None)
                if usage_meta:
                    pending_usage = usage_meta
                yield chunk
        finally:
            if pending_usage is not None:
                _record_llm_feature_usage(self, pending_usage)

    async def _astream_impl(self, *args, **kwargs):
        """async 流式调用（带运行时兜底）。"""
        input_value = args[0] if args else kwargs.get("input")
        attempts: list[dict[str, Any]] = []
        started_at = _time.perf_counter()
        # 媒体不可达（media_fetch_failed）只剥离重试一次：同一请求多轮重试无意义，
        # 且已产出 chunk 后不能重放（会重复推送）。
        media_sanitized = False
        # 1) 当前模型/Key 按预算重连（仅在完全未产出 chunk 时切换，避免重复推送）
        for attempt_index in range(self._retry_attempts):
            yielded_any_chunk = False
            try:
                async for chunk in object.__getattribute__(self, "_primary_model").astream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
            except Exception as exc:
                if (
                    not media_sanitized
                    and not yielded_any_chunk
                    and _is_media_fetch_error(exc)
                ):
                    media_sanitized = True
                    sanitized = _sanitize_media_messages(args, kwargs)
                    if sanitized is not None:
                        logger.warning("LLM 输入中的远程媒体不可达，剥离媒体块后重试一次")
                        retry_args, retry_kwargs = sanitized
                        try:
                            async for chunk in object.__getattribute__(
                                self, "_primary_model"
                            ).astream(*retry_args, **retry_kwargs):
                                yielded_any_chunk = True
                                yield chunk
                            return
                        except Exception as retry_exc:  # noqa: BLE001
                            logger.warning("剥离媒体后重试仍失败: %s", retry_exc)
                            exc = retry_exc
                if yielded_any_chunk:
                    self._record_failure(attempts, "primary", self._primary_model, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    if attempts:
                        self._record_failure(attempts, "primary", self._primary_model, exc)
                        self._report_failover(
                            attempts, outcome="failed", effective_model=None, started_at=started_at
                        )
                    raise
                self._record_failure(attempts, "primary", self._primary_model, exc)
                logger.warning(
                    "LLM 运行时astream失败（第 %d/%d 次），尝试 Key/同档候选/默认兜底: requested=%s error=%s",
                    attempt_index + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
                if _is_immediate_failover_error(exc):
                    break
                await self._await_before_retry(exc, attempt_index)
            else:
                if attempts:
                    self._report_failover(
                        attempts,
                        outcome="recovered",
                        effective_model=self._primary_model,
                        started_at=started_at,
                    )
                return
        # 2) 同模型的其他 Key（Key 池轮换）
        for key_model in self._load_key_variants():
            yielded_any_chunk = False
            try:
                async for chunk in key_model.astream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
            except Exception as exc:
                if yielded_any_chunk:
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "key_rotation", key_model, exc)
                logger.warning(
                    "同模型其他 Key 调用astream失败，尝试下一个 Key/候选模型: model=%s error=%s",
                    self._model_descriptor(key_model),
                    exc,
                )
                continue
            self._promote_model(key_model)
            self._report_failover(
                attempts, outcome="recovered", effective_model=key_model, started_at=started_at
            )
            return
        # 3) 同档/同价/其他 active chat 候选模型轮换
        for candidate in self._load_candidates():
            yielded_any_chunk = False
            try:
                async for chunk in candidate.astream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
            except Exception as exc:
                if yielded_any_chunk:
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "model_candidate", candidate, exc)
                logger.warning(
                    "候选模型调用astream失败，尝试下一个候选/默认兜底: candidate=%s error=%s",
                    self._model_descriptor(candidate),
                    exc,
                )
                continue
            self._promote_model(candidate)
            self._report_failover(
                attempts, outcome="recovered", effective_model=candidate, started_at=started_at
            )
            return
        # 4) 候选耗尽后回退默认模型
        fallback_model = None
        yielded_any_chunk = False
        try:
            fallback_model = self._get_fallback_model()
            async for chunk in fallback_model.astream(*args, **kwargs):
                yielded_any_chunk = True
                yield chunk
        except Exception as exc:
            self._record_failure(attempts, "default_fallback", fallback_model, exc)
            self._report_failover(
                attempts,
                outcome="failed_partial" if yielded_any_chunk else "failed",
                effective_model=None,
                started_at=started_at,
            )
            raise
        self._promote_model(fallback_model)
        self._report_failover(
            attempts, outcome="recovered", effective_model=fallback_model, started_at=started_at
        )

    @staticmethod
    def _create_native_openai_stream(model: Any, messages: Any, tools: Any, kwargs: dict[str, Any]):
        """用模型底层 OpenAI client 发起原生流式请求（保留 reasoning_content 等原始字段）。"""
        client = getattr(model, "client", None) or getattr(model, "openai_client", None)
        model_name = (
            getattr(model, "model_name", None)
            or getattr(model, "model", None)
            or ""
        )
        if client is None or not model_name:
            raise RuntimeError("模型不支持原生 OpenAI 流式调用")
        request: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": True,
            # 直答计费依赖流末尾 usage；OpenAI 兼容协议需显式开启
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = tools
        request.update(kwargs)
        return client.create(**request)

    def stream_openai_chunks(self, messages: Any, *, tools: Any = None, **kwargs):
        """原生 OpenAI chunk 流式调用 + 完整故障转移。

        为什么需要：直答执行器为了保留 ``reasoning_content`` 会绕过 LangChain，
        直接取 ``llm.client`` 发请求。历史实现从代理上 ``getattr("client")`` 会
        取到**内层主模型**的 client，等于绕过整个故障转移链（2026-10-22 E2E：
        opencode 401 仍直接冒到用户）。本方法把「原生流式」纳入同一套
        Key 轮换 / 同档同价候选 / 粘性切换 / 观测记录。
        """
        attempts: list[dict[str, Any]] = []
        started_at = _time.perf_counter()
        input_value = messages

        def _iterate(model: Any, state: dict[str, bool]):
            for chunk in self._create_native_openai_stream(model, messages, tools, kwargs):
                state["yielded"] = True
                yield chunk

        def _attempt_stage(model: Any, stage: str):
            """返回 (是否已完整结束, 生成器)；异常在调用方统一处理。"""
            state = {"yielded": False}
            return state, _iterate(model, state)

        # 1) 当前模型/Key
        for attempt_index in range(self._retry_attempts):
            state, iterator = _attempt_stage(self._primary_model, "primary")
            try:
                yield from iterator
            except Exception as exc:
                if state["yielded"]:
                    self._record_failure(attempts, "primary", self._primary_model, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    if attempts:
                        self._record_failure(attempts, "primary", self._primary_model, exc)
                        self._report_failover(
                            attempts, outcome="failed", effective_model=None, started_at=started_at
                        )
                    raise
                self._record_failure(attempts, "primary", self._primary_model, exc)
                logger.warning(
                    "原生流式调用失败（第 %d/%d 次），尝试 Key/同档候选/默认兜底: requested=%s error=%s",
                    attempt_index + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
                if _is_immediate_failover_error(exc):
                    break
                self._wait_before_retry(exc, attempt_index)
            else:
                if attempts:
                    self._report_failover(
                        attempts,
                        outcome="recovered",
                        effective_model=self._primary_model,
                        started_at=started_at,
                    )
                return

        # 2) 同模型其他 Key
        for key_model in self._load_key_variants():
            state, iterator = _attempt_stage(key_model, "key_rotation")
            try:
                yield from iterator
            except Exception as exc:
                if state["yielded"]:
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "key_rotation", key_model, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "key_rotation", key_model, exc)
                logger.warning(
                    "同模型其他 Key 原生流式失败，尝试下一个 Key/候选: model=%s error=%s",
                    self._model_descriptor(key_model),
                    exc,
                )
                continue
            self._promote_model(key_model)
            self._report_failover(
                attempts, outcome="recovered", effective_model=key_model, started_at=started_at
            )
            return

        # 3) 同档/同价/其他 active chat 候选
        for candidate in self._load_candidates():
            state, iterator = _attempt_stage(candidate, "model_candidate")
            try:
                yield from iterator
            except Exception as exc:
                if state["yielded"]:
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed_partial", effective_model=None, started_at=started_at
                    )
                    raise
                if not self._can_fallback(input_value, exc):
                    self._record_failure(attempts, "model_candidate", candidate, exc)
                    self._report_failover(
                        attempts, outcome="failed", effective_model=None, started_at=started_at
                    )
                    raise
                self._record_failure(attempts, "model_candidate", candidate, exc)
                logger.warning(
                    "候选模型原生流式失败，尝试下一个候选/默认兜底: candidate=%s error=%s",
                    self._model_descriptor(candidate),
                    exc,
                )
                continue
            self._promote_model(candidate)
            self._report_failover(
                attempts, outcome="recovered", effective_model=candidate, started_at=started_at
            )
            return

        # 4) 默认兜底
        fallback_model = None
        state = {"yielded": False}
        try:
            fallback_model = self._get_fallback_model()
            for chunk in self._create_native_openai_stream(
                fallback_model, messages, tools, kwargs
            ):
                state["yielded"] = True
                yield chunk
        except Exception as exc:
            self._record_failure(attempts, "default_fallback", fallback_model, exc)
            self._report_failover(
                attempts,
                outcome="failed_partial" if state["yielded"] else "failed",
                effective_model=None,
                started_at=started_at,
            )
            raise
        self._promote_model(fallback_model)
        self._report_failover(
            attempts, outcome="recovered", effective_model=fallback_model, started_at=started_at
        )

    async def abatch(self, *args, **kwargs):
        return await self._acall_method_with_fallback("abatch", *args, **kwargs)

    def bind(self, *args, **kwargs):
        return self._with_transform("bind", *args, **kwargs)

    def bind_tools(self, *args, **kwargs):
        return self._with_transform("bind_tools", *args, **kwargs)

    def with_structured_output(self, *args, **kwargs):
        return self._with_transform("with_structured_output", *args, **kwargs)

    def get_num_tokens_from_messages(self, messages):
        token_counter = getattr(object.__getattribute__(self, "_primary_model"), "get_num_tokens_from_messages", None)
        if callable(token_counter):
            try:
                return token_counter(messages)
            except (NotImplementedError, ImportError, AttributeError):
                logger.warning(
                    "模型 %s 不支持 get_num_tokens_from_messages，使用 tiktoken/字符估算兜底",
                    self._requested_model_ref,
                )
        return _estimate_num_tokens_from_messages(messages)

    def __getattr__(self, name: str):
        try:
            return getattr(object.__getattribute__(self, "_primary_model"), name)
        except AttributeError as exc:
            raise AttributeError(name) from exc


@dataclass
class RuntimeModelResolution:
    """运行时模型解析结果。"""
    llm: BaseLanguageModel
    requested_model_config: dict[str, Any]
    effective_model_config: dict[str, Any]
    capabilities: dict[str, Any]
    resolution_action: str


@inject
@dataclass
class LanguageModelService(BaseService):
    """语言模型服务"""
    db: SQLAlchemy
    language_model_manager: LanguageModelManager

    IMAGE_REQUEST_POLICY_STRICT = "strict"
    IMAGE_REQUEST_POLICY_AUTO_UPGRADE = "auto_upgrade"
    ENTRYPOINT_DEBUGGER = "debugger"
    ENTRYPOINT_WEB_APP = "web_app"
    ENTRYPOINT_OPENAPI = "openapi"
    ENTRYPOINT_ASSISTANT_AGENT = "assistant_agent"
    ENTRYPOINT_PUBLIC_A2A = "public_a2a"

    def get_language_models(self) -> list[dict[str, Any]]:
        """获取 钰见我 项目中的所有模型列表信息

        从动态 resource_pool_config 表中读取模型，
        使 AppConfig 选模型时能看到管理端配置的全部模型。
        """
        # 1.从数据库获取所有活跃模型，按 provider 分组
        from internal.model.resource_pool_entity import ResourcePoolConfig
        from internal.extension.database_extension import db

        dynamic_by_provider: dict[str, list[dict[str, Any]]] = {}
        try:
            dynamic_models = db.session.query(ResourcePoolConfig).filter(
                ResourcePoolConfig.status == "active",
            ).all()
            for m in dynamic_models:
                if m.provider not in dynamic_by_provider:
                    dynamic_by_provider[m.provider] = []
                dynamic_by_provider[m.provider].append({
                    "model_id": str(m.id),
                    "model_name": m.model_name,
                    "label": m.display_name or m.model_name,
                    "model_type": getattr(m, "model_type", None) or "chat",
                    "features": m.capabilities or [],
                    "context_windows": (m.max_input_tokens or 0),
                    "max_output_tokens": (m.max_output_tokens or 0),
                    "attributes": {"tier": m.tier, "base_url": ""},
                    "metadata": {
                        "price_per_1k_tokens": str(m.price_per_1k_tokens),
                        "embedding_dimension": int(getattr(m, "embedding_dimension", 0) or 0),
                    },
                    "parameters": [],
                })
        except Exception:
            logger.warning("查询 resource_pool_config 动态模型失败", exc_info=True)

        # 2.获取 provider 元数据列表（从数据库懒加载）
        providers = self.language_model_manager.get_providers()

        # 3.合并 provider 元数据与模型列表
        language_models = []
        for idx, pe in enumerate(providers):
            language_models.append({
                "name": pe.name,
                "position": idx + 1,
                "label": pe.label,
                "icon": pe.icon,
                "description": pe.description,
                "background": pe.background,
                "support_model_types": pe.supported_model_types,
                "models": dynamic_by_provider.pop(pe.name, []),
            })

        # 4.添加有模型但无 provider 元数据的 provider
        next_position = len(language_models) + 1
        for provider_name, models in dynamic_by_provider.items():
            language_models.append({
                "name": provider_name,
                "position": next_position,
                "label": provider_name,
                "icon": "icon.png",
                "description": "",
                "background": "#FFFFFF",
                "support_model_types": ["chat"],
                "models": models,
            })
            next_position += 1

        return language_models

    def get_language_model(self, provider_name: str, model_name: str) -> dict[str, Any]:
        """根据传递的提供者名字+模型名字获取模型详细信息"""
        # 直接通过 manager 懒加载模型实体（内部会校验 provider 存在性）
        model_entity = self.language_model_manager.get_or_load_model_entity(provider_name, model_name)
        return convert_model_to_dict(model_entity)

    @classmethod
    def _get_config_value(cls, key: str, default: Any = None) -> Any:
        """优先从 Flask 配置读取，其次从环境变量读取。"""
        if has_app_context():
            return current_app.config.get(key, default)
        return os.getenv(key, default)

    @classmethod
    def get_default_model_config(cls) -> dict[str, Any]:
        """返回默认文本模型配置。

        通过 injector 获取自身实例，从数据库查询 priority 最高的 active 模型，
        不再硬编码任何 provider/model。
        """
        with _ensure_app_context():
            from app.http.module import injector
            svc = injector.get(LanguageModelService)
            return svc._load_default_model_config_from_db(tier=None)

    @classmethod
    def get_assistant_agent_model_config(cls) -> dict[str, Any]:
        """返回辅助 Agent 的基础模型配置（保留旧签名；来源信息见 with_source 版本）。"""
        return cls.get_assistant_agent_model_with_source()[0]

    @classmethod
    def get_assistant_agent_model_with_source(cls) -> tuple[dict[str, Any], str]:
        """辅助 Agent 主模型配置 **+ 来源**（`feature:assistant_agent`/`feature:conductor`/`default`）。

        为什么要返回来源：主模型此前由代码硬编码 `tier="3"` 决定，池解析成功就**覆盖**
        管理员在「公共 AI 配置」里绑的模型（2026-10-19 确认）。修法不是删掉档位兜底，
        而是让调用方**分清「管理员绑过」与「没绑」**：绑过就听管理员的（不再传档位），
        没绑才按 admin 配置的默认档位走池。来源串就是这个判据，调用方无需重复查库。
        """
        with _ensure_app_context():
            from app.http.module import injector
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            svc = injector.get(LanguageModelService)
            feature_svc = injector.get(PublicAIFeatureService)

            # 1. 优先使用公共 AI 配置中绑定的模型
            for feature_key in ("assistant_agent", "conductor"):
                model_config = feature_svc.get_feature_model_config(feature_key)
                if model_config is not None:
                    feature_svc.touch_last_called(feature_key)
                    return (
                        {
                            "provider": model_config.provider,
                            "model": model_config.model_name,
                            "parameters": {},
                        },
                        f"feature:{feature_key}",
                    )

            # 2. 回退到数据库中任意 active 模型（不限制 tier）
            return svc._load_default_model_config_from_db(tier=None), "default"

    def _load_default_model_config_from_db(self, tier: str | None = None) -> dict[str, Any]:
        """从数据库查询默认模型配置。

        Args:
            tier: 指定档位时按 tier 过滤；None 时取 priority 最高的 active chat 模型

        Returns:
            {provider, model, parameters} 字典

        Raises:
            NotFoundException: 数据库无可用模型
        """
        from internal.model.resource_pool_entity import ResourcePoolConfig

        query = self.db.session.query(ResourcePoolConfig).filter_by(status="active")
        # 默认对话模型必须是 chat 类型：tier 为空时若不过滤，可能选中 embedding/rerank
        # 等非对话模型作为对话兜底，导致模型调用返回非 JSON 报错
        query = query.filter(ResourcePoolConfig.model_type == "chat")
        if tier:
            query = query.filter(ResourcePoolConfig.tier == tier)
        config = query.order_by(
            ResourcePoolConfig.priority.desc(),
            ResourcePoolConfig.created_at.asc(),
        ).first()
        if config is None:
            raise NotFoundException(
                f"数据库无可用 active 模型（tier={tier or 'any'}），请在 admin 中配置模型池"
            )
        return {
            "provider": config.provider,
            "model": config.model_name,
            "parameters": {},
        }

    @classmethod
    def get_provider_credentials(
        cls,
        provider: str | None = None,
        model_type: str | None = None,
    ) -> dict[str, str]:
        """从数据库查询 provider 的 API 凭证（api_key + base_url + model_name）。

        用于非 Chat 类的 LLM 服务（audio/rerank/embedding/image）从数据库获取凭证，
        替代原来从环境变量读取的方式。

        Args:
            provider: 指定 provider 名称（如 "SiliconFlow"）。为 None 时按 model_type 查询。
            model_type: 指定模型类型（如 "speech_to_text"/"rerank"/"embedding"/"text_to_image"）。
                       provider 和 model_type 至少传一个；同时提供时以 provider 优先。

        Returns:
            {"api_key": "...", "base_url": "...", "model": "...", "provider": "..."}
            查询失败或无配置时返回空字典。
        """
        with _ensure_app_context():
            from app.http.module import injector
            svc = injector.get(LanguageModelService)
            return svc._load_provider_credentials_from_db(provider=provider, model_type=model_type)

    @classmethod
    def list_provider_credentials(
        cls,
        model_type: str,
        *,
        include_keywords: tuple[str, ...] = (),
        exclude_keywords: tuple[str, ...] = (),
        scenes: tuple[str, ...] = (),
        match_all_scenes: bool = False,
    ) -> list[dict[str, str]]:
        """按 model_type 列出**全部**可用凭证候选（按优先级排序）。

        用途：同一能力配了多个供应商时（如图片生成：SiliconFlow Qwen-Image +
        魔搭 MiniMax），工具可逐个尝试、失败切换下一候选。

        Args:
            include_keywords / exclude_keywords: 按 model_name 子串过滤。
                **优先用 ``scenes``**——按名字猜（如排除 `*Edit*`）不可靠：
                模型命名各供应商不一致，且一个模型可能同时支持多场景。
            scenes: **按能力场景过滤**（2026-12-02 新增）。模型 `capabilities`
                里的结构化标识形如 ``scene:text_to_image`` / ``scene:image_edit``
                / ``scene:layer_split``。传多个时默认「任一命中」（OR）。
                未声明任何 ``scene:*`` 的模型**不参与 scene 过滤结果**
                （fail-closed：宁缺勿错配）。
            match_all_scenes: True 时要求**全部**场景都支持（AND），
                用于「既要编辑又出透明背景」这类复合需求。

        场景标识与中文展示标签并存：中文标签给管理员/用户看，
        ``scene:*`` 给程序判定。工具不应再靠 model_name 猜能力。
        """
        with _ensure_app_context():
            from app.http.module import injector

            svc = injector.get(LanguageModelService)
            return svc._list_provider_credentials_from_db(
                model_type,
                include_keywords,
                exclude_keywords,
                scenes=scenes,
                match_all_scenes=match_all_scenes,
            )

    #: 场景标识前缀（`capabilities` 里与中文展示标签并存的机器可读标识）
    SCENE_PREFIX: ClassVar[str] = "scene:"

    #: 全部合法场景标识（按 model_type 分组，仅作文档/校验用途；
    #: 过滤时不限死，允许新场景先落库再由调用方使用）
    KNOWN_SCENES: ClassVar[dict[str, tuple[str, ...]]] = {
        "image_generation": (
            "text_to_image",     # 文生图
            "image_edit",        # 图片编辑（多轮/局部/框选）
            "image_to_image",    # 图生图（参考图生成）
            "layer_split",       # 图层拆分（PSD 源文件）
            "transparent",       # 透明背景
            "text_render",       # 文字渲染/OCR 富文本
        ),
        "video_generation": (
            "text_to_video",
            "image_to_video",
            "video_reference",
        ),
        "tts": (
            "text_to_audio",
            "voice_reference",
            "video_dub",
            "audio_track_split",
        ),
    }

    @classmethod
    def _extract_model_scenes(cls, model_record) -> set[str]:
        """从模型 `capabilities` 里提取结构化场景标识（`scene:xxx`）。

        ## 为什么需要（2026-12-02）

        `capabilities` 此前只有自由中文标签（「文生图」「图片生成」「图片编辑」
        「交互编辑」…19 种，语义大量重叠），工具无法程序化判定「这个模型能不能
        做图片编辑 / 生成 PSD」。于是只能靠 `model_name` 子串猜
        （如 `exclude_keywords=("Edit",)`），而模型命名各供应商不一致。

        现在与中文标签并存结构化标识：`["文生图", "scene:text_to_image"]`。
        提取时大小写归一，前缀后部分即场景名。

        Returns:
            小写场景名集合（如 ``{"text_to_image"}``）；无声明时返回空集。
        """
        try:
            caps = getattr(model_record, "capabilities", None) or []
            if not isinstance(caps, (list, tuple)):
                return set()
            prefix = cls.SCENE_PREFIX
            scenes: set[str] = set()
            for item in caps:
                text = str(item or "").strip()
                if not text.lower().startswith(prefix):
                    continue
                name = text[len(prefix):].strip().lower()
                if name:
                    scenes.add(name)
            return scenes
        except Exception:
            return set()

    def _list_provider_credentials_from_db(
        self,
        model_type: str,
        include_keywords: tuple[str, ...] = (),
        exclude_keywords: tuple[str, ...] = (),
        *,
        scenes: tuple[str, ...] = (),
        match_all_scenes: bool = False,
    ) -> list[dict[str, str]]:
        from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
        from internal.model.model_provider_entity import ModelProviderConfig
        from internal.service.admin_model_pool_service import (
            decrypt_key_value,
            normalize_provider_base_url,
        )

        if not model_type:
            return []
        models = (
            self.db.session.query(ResourcePoolConfig)
            .filter_by(status="active", model_type=model_type)
            .order_by(ResourcePoolConfig.priority.desc(), ResourcePoolConfig.created_at.asc())
            .all()
        )
        results: list[dict[str, str]] = []
        seen: set[str] = set()
        for model_record in models:
            model_name = str(model_record.model_name or "")
            lowered = model_name.lower()
            if include_keywords and not any(k.lower() in lowered for k in include_keywords):
                continue
            if exclude_keywords and any(k.lower() in lowered for k in exclude_keywords):
                continue
            # 场景过滤（2026-12-02）：按 capabilities 里的 scene:* 结构化标识判定。
            # 未声明 scene 的模型不参与（fail-closed），避免「靠名字猜能力」。
            if scenes:
                model_scenes = self._extract_model_scenes(model_record)
                if not model_scenes:
                    continue
                wanted = {str(x).strip().lower() for x in scenes if str(x).strip()}
                if match_all_scenes:
                    if not wanted.issubset(model_scenes):
                        continue
                elif not (wanted & model_scenes):
                    continue
            if model_name in seen:
                continue
            key = (
                self.db.session.query(ModelKeyConfig)
                .filter(
                    ModelKeyConfig.provider == model_record.provider,
                    ModelKeyConfig.status == "active",
                )
                .order_by(ModelKeyConfig.used_credits.asc(), ModelKeyConfig.created_at.asc())
                .first()
            )
            if key is None:
                continue
            provider_config = (
                self.db.session.query(ModelProviderConfig)
                .filter_by(name=model_record.provider)
                .first()
            )
            base_url = (
                normalize_provider_base_url(
                    provider_config.default_base_url,
                    is_full_url=bool(getattr(provider_config, "is_full_url", False)),
                )
                if provider_config and provider_config.default_base_url
                else ""
            )
            if not base_url:
                continue
            seen.add(model_name)
            results.append(
                {
                    "api_key": decrypt_key_value(key.key_value_encrypted),
                    "base_url": base_url,
                    "model": model_name,
                    "provider": model_record.provider,
                    # 资源行 id：调用方按实际用量计费时必须用它去 charge_resource。
                    # 2026-12-03 核查发现：图片/视频生成工具只拿到凭证、没有资源 id，
                    # 于是「模型池已配按次价、工具却从不扣费」——计费链路断在这一层。
                    "id": str(model_record.id),
                }
            )
        return results

    def _load_provider_credentials_from_db(
        self,
        provider: str | None = None,
        model_type: str | None = None,
    ) -> dict[str, str]:
        """从数据库查询 provider 凭证。"""
        from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
        from internal.model.model_provider_entity import ModelProviderConfig
        from internal.service.admin_model_pool_service import decrypt_key_value, normalize_provider_base_url

        if not provider and not model_type:
            return {}

        query = self.db.session.query(ResourcePoolConfig).filter_by(status="active")
        if provider:
            query = query.filter(ResourcePoolConfig.provider == provider)
        if model_type:
            query = query.filter(ResourcePoolConfig.model_type == model_type)
        model_record = query.order_by(
            ResourcePoolConfig.priority.desc(),
            ResourcePoolConfig.created_at.asc(),
        ).first()
        if model_record is None:
            return {}

        key = self.db.session.query(ModelKeyConfig).filter(
            ModelKeyConfig.provider == model_record.provider,
            ModelKeyConfig.status == "active",
        ).order_by(
            ModelKeyConfig.used_credits.asc(),
            ModelKeyConfig.created_at.asc(),
        ).first()
        if key is None:
            return {}

        provider_config = self.db.session.query(ModelProviderConfig).filter_by(
            name=model_record.provider,
        ).first()

        return {
            "api_key": decrypt_key_value(key.key_value_encrypted),
            "base_url": (
                normalize_provider_base_url(
                    provider_config.default_base_url,
                    is_full_url=bool(getattr(provider_config, "is_full_url", False)),
                ) if provider_config and provider_config.default_base_url else ""
            ),
            "model": model_record.model_name,
            "provider": model_record.provider,
        }

    @classmethod
    def get_cheap_chat_model(cls):
        """返回用于意图判断等轻量任务的 cheap 档 LLM 实例。

        通过依赖注入获取 LanguageModelService 实例，走完整的 compatible_api 分发链路，
        根据数据库中模型的 compatible_api 字段选择正确的 Chat 类（如 ChatOpenAI）。
        """
        return cls._get_runtime_chat_model_by_tier("1")

    @classmethod
    def get_chat_model_by_tier(cls, tier: str = "1"):
        """根据档位返回对应 LLM 实例。走完整的 compatible_api 分发链路。"""
        return cls._get_runtime_chat_model_by_tier(tier)

    @classmethod
    def get_chat_model_by_capabilities(cls, required: list[str] | tuple[str, ...] | None):
        """按**能力**从模型池取 LLM 实例（用于指挥官给子任务派「擅长该事的模型」）。

        与 `get_chat_model_by_tier` 的分工：档位回答「多贵」，能力回答「擅长什么」。
        能力标签一律读 admin 模型池（`/admin/models`），代码不写死任何模型白名单。

        Returns:
            (llm, model_config, reason)；无匹配模型时 llm 为 None（调用方回退档位并记日志）。
        """
        with _ensure_app_context():
            from app.http.module import injector
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            svc = injector.get(RuntimeModelPoolService)
            model, _, reason = svc.select_model_by_capabilities(required, model_type="chat")
            if model is None:
                return None, None, reason
            key = svc.select_key(model.id)
            if key is None:
                return None, model, f"{reason}；但该模型无可用 Key，未实例化"
            try:
                llm = cls._instantiate_model_from_pool_config(model)
            except Exception:
                logger.warning("按能力选中的模型实例化失败：%s", model.model_name, exc_info=True)
                llm = None
            return llm, model, reason

    @classmethod
    def get_chat_model_by_model_id(cls, model_id: Any):
        """按模型池 **model_id** 取 LLM 实例（指挥官显式指定的模型走这条）。

        只认池内 active 行；不存在/停用/无可用 Key 时返回 (None, reason)，
        由调用方回退——绝不静默换成别的模型（"指定了却不是它"比"没指定"更难排查）。
        """
        with _ensure_app_context():
            from app.http.module import injector
            from internal.model.resource_pool_entity import ResourcePoolConfig
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            text = str(model_id or "").strip()
            if not text:
                return None, "model_id 为空"
            svc = injector.get(LanguageModelService)
            try:
                target = (
                    svc.db.session.query(ResourcePoolConfig)
                    .filter(str(ResourcePoolConfig.id) == text, ResourcePoolConfig.status == "active")
                    .one_or_none()
                )
            except Exception:
                target = None
            if target is None:
                return None, f"模型池中无 active 模型 id={text}"
            pool_service = injector.get(RuntimeModelPoolService)
            if pool_service.select_key(target.id) is None:
                return None, f"模型 {target.model_name} 无可用 Key"
            try:
                return cls._instantiate_model_from_pool_config(target), ""
            except Exception:
                logger.warning("按 model_id 实例化失败 id=%s", text, exc_info=True)
                return None, f"模型 {target.model_name} 实例化失败"

    @classmethod
    def _get_runtime_chat_model_by_tier(cls, tier: str, model_type: str | None = None):
        """统一运行时 LLM 获取入口：通过 injector 获取 LanguageModelService 实例，
        走 _try_resolve_pool_llm → _instantiate_language_model → ModelClassRegistry 分发链路。

        在后台线程（记忆系统等）中调用时，由 _ensure_app_context 保证上下文可用。
        所有 LLM 获取统一走数据库配置，不再有任何硬编码 provider/key。
        """
        tier = (tier or "1").strip()
        with _ensure_app_context():
            from app.http.module import injector
            svc = injector.get(LanguageModelService)
            result = svc._try_resolve_pool_llm(tier, model_type)
            if result is not None:
                llm, config = result
                # 后台功能（记忆、摘要等）同样要有故障转移：绑定的模型/Key 失效时
                # 不能让整个功能停摆。
                return svc._wrap_runtime_fallback_model(
                    llm,
                    config,
                    tier=str(config.get("__tier_effective") or tier),
                )
            # 降级到默认模型（也走 DB 配置，无硬编码）。
            # 显式记录：请求档位没有可用模型/Key 时，实际执行模型不再受档位约束，
            # 不能把这次调用当成"档位成功"（排障时以本行为准）。
            fallback_llm = svc.load_default_language_model()
            logger.warning(
                "档位解析失败，显式降级到默认模型 tier=%s model_type=%s（实际模型不受该档位约束）",
                tier,
                model_type or "chat",
            )
            return fallback_llm

    @classmethod
    def get_feature_model(cls, feature_key: str):
        """根据公共 AI 功能键返回 LLM 实例。

        优先读取 public_ai_feature_config 表中该 feature_key 绑定的模型；
        未配置或模型不可用时，按 fallback_tier 自动降级到模型池中的对应档位模型。
        功能记录存在且 enabled=false 时，直接抛出 FailException，调用方应自行降级或中止。

        Args:
            feature_key: 功能键，如 "icon_prompt"、"memory_consolidation"、"intent_recognition"

        Returns:
            BaseLanguageModel 实例
        """
        with _ensure_app_context():
            from app.http.module import injector
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            svc = injector.get(PublicAIFeatureService)
            if getattr(svc, "is_tool_billing_switch", lambda _key: False)(feature_key):
                # 工具计费开关不是模型绑定项：计费只走 feature_billable，
                # 绝不允许误调用 get_feature_model 后凭空发起一次 LLM 调用。
                raise FailException(f"工具计费开关不是公共 AI 功能: {feature_key}")
            if not svc.is_feature_enabled(feature_key):
                raise FailException(f"公共 AI 功能已关闭: {feature_key}")

            # 1. 优先使用功能绑定的模型
            model_config = svc.get_feature_model_config(feature_key)
            if model_config is not None:
                llm = cls._instantiate_model_from_pool_config(model_config)
                if llm is not None:
                    svc.touch_last_called(feature_key)
                    _mark_feature_key(llm, feature_key)
                    return llm
                logger.warning("get_feature_model: 绑定模型实例化失败 feature_key=%s model=%s", feature_key, model_config.model_name)

            # 2. 回退到 fallback_tier（按 model_type 过滤，防止类型不匹配）
            fallback_tier = svc.get_feature_fallback_tier(feature_key)
            model_type = svc.get_feature_model_type(feature_key)
            llm = cls._get_runtime_chat_model_by_tier(fallback_tier, model_type)
            if llm is not None:
                svc.touch_last_called(feature_key)
                _mark_feature_key(llm, feature_key)
            return llm

    @classmethod
    def bind_billing_feature_key(cls, llm, feature_key: str):
        """给已解析的 LLM 绑定独立记账 feature_key（不改变模型来源）。

        用于「模型解析复用同一链、但成本归属到独立来源」的场景（如管理端 Agent
        复用用户端主模型解析，记账仍标 admin_agent 以便计费中心看到平台成本）。
        """
        _mark_feature_key(llm, feature_key)
        return llm

    @classmethod
    def is_feature_enabled(cls, feature_key: str) -> bool:
        """检查公共 AI 功能是否启用；未配置记录视为启用。"""
        with _ensure_app_context():
            from app.http.module import injector
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            return injector.get(PublicAIFeatureService).is_feature_enabled(feature_key)

    @classmethod
    def get_feature_credentials(cls, feature_key: str) -> dict[str, str]:
        """根据公共 AI 功能键返回非 Chat 类凭证（api_key + base_url + model）。

        用于 image_generation / audio / rerank 等非 Chat 类功能的凭证获取。
        直接从功能绑定的 model_config_id 对应 ResourcePoolConfig 记录读取凭证
        （provider + base_url + API Key）。未绑定模型时返回空字典。

        Args:
            feature_key: 功能键，如 "icon_image_generation"

        Returns:
            {"api_key": "...", "base_url": "...", "model": "...", "provider": "..."}
            未绑定模型时返回空字典。
        """
        with _ensure_app_context():
            from app.http.module import injector
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            svc = injector.get(PublicAIFeatureService)
            model_config = svc.get_feature_model_config(feature_key)

            if model_config is not None:
                # 使用绑定模型的 provider 凭证
                creds = cls.get_provider_credentials(provider=model_config.provider)
                if creds:
                    svc.touch_last_called(feature_key)
                    # 覆盖 model 为功能绑定的具体模型
                    creds["model"] = model_config.model_name
                    return creds

            return {}

    @classmethod
    def _instantiate_model_from_pool_config(cls, model_config) -> object | None:
        """从 ResourcePoolConfig 记录实例化 LLM。"""
        try:
            svc = cls._get_service_instance()
            config_dict = {
                "provider": model_config.provider,
                "model": model_config.model_name,
                "parameters": {},
            }
            # 加载 key 覆盖（与 resolve_runtime_language_model 一致）
            # _try_load_key_overrides_for_config 返回 attribute_overrides（api_key/base_url），
            # 必须作为 attribute_overrides 传入，不能替换 config_dict（否则丢失 provider/model）
            attribute_overrides = svc._try_load_key_overrides_for_config(config_dict)

            llm = svc._instantiate_language_model(config_dict, attribute_overrides=attribute_overrides)
            # 按能力/按 id 选中的模型同样必须能故障转移，否则「绑定的模型挂了」仍会阻塞。
            return svc._wrap_runtime_fallback_model(llm, config_dict)
        except Exception:
            logger.warning("_instantiate_model_from_pool_config: 实例化失败", exc_info=True)
            return None

    @classmethod
    def _get_service_instance(cls):
        """获取 LanguageModelService 实例（通过 injector）。"""
        with _ensure_app_context():
            from app.http.module import injector
            return injector.get(LanguageModelService)

    def _load_model_components(self, model_config: dict[str, Any], *, use_async_class: bool = False) -> tuple[Any, Any, Any]:
        """从数据库懒加载 provider/model 实体和 model_class

        返回 (provider_entity, model_entity, model_class)
        """
        normalized_model_config = deepcopy(model_config or {})
        provider_name = str(normalized_model_config.get("provider", "")).strip()
        model_name = str(normalized_model_config.get("model", "")).strip()

        # 懒加载 provider 和 model entity（从 DB）
        provider_entity = self.language_model_manager.get_or_load_provider(provider_name)
        model_entity = self.language_model_manager.get_or_load_model_entity(provider_name, model_name)

        # 从 model_entity.metadata 获取 compatible_api，再通过 ModelClassRegistry 解析
        compatible_api = model_entity.metadata.get("compatible_api", "openai")
        model_type = model_entity.model_type if isinstance(model_entity.model_type, str) else (
            model_entity.model_type.value if hasattr(model_entity.model_type, 'value') else str(model_entity.model_type)
        )

        from internal.core.language_model.model_class_registry import ModelClassRegistry
        if use_async_class:
            model_class = ModelClassRegistry.resolve_async(compatible_api, model_type)
        else:
            model_class = ModelClassRegistry.resolve(compatible_api, model_type)

        return provider_entity, model_entity, model_class

    def _instantiate_language_model(self, model_config: dict[str, Any], attribute_overrides: dict[str, Any] | None = None) -> BaseLanguageModel:
        """严格按模型配置实例化同步语言模型（ChatOpenAI 等）。"""
        return self._instantiate_model(model_config, attribute_overrides=attribute_overrides, use_async_class=False)

    def _instantiate_async_language_model(self, model_config: dict[str, Any], attribute_overrides: dict[str, Any] | None = None) -> BaseLanguageModel:
        """严格按模型配置实例化异步语言模型（AsyncChatOpenAI 等，供 asyncio 链路使用）。"""
        return self._instantiate_model(model_config, attribute_overrides=attribute_overrides, use_async_class=True)

    def _instantiate_model(self, model_config: dict[str, Any], attribute_overrides: dict[str, Any] | None = None, *, use_async_class: bool = False) -> BaseLanguageModel:
        """严格按模型配置实例化语言模型（同步/异步由 use_async_class 决定）。"""
        provider_entity, model_entity, model_class = self._load_model_components(model_config, use_async_class=use_async_class)
        normalized_model_config = deepcopy(model_config or {})
        attributes = deepcopy(getattr(model_entity, "attributes", {}) or {})
        # Key/模型标识是「观测与 Key 轮换」的元数据，不是模型构造参数：
        # 由 _try_load_key_overrides_for_config / _try_resolve_pool_llm 以保留键注入，
        # 这里剥离后挂到代理上，绝不能透传给 ChatOpenAI（否则 unknown kwarg 直接崩）。
        credential_key_id: str | None = None
        pool_model_id: str | None = None
        if attribute_overrides:
            for name, value in attribute_overrides.items():
                if name == "__credential_key_id":
                    credential_key_id = str(value) if value else None
                    continue
                if name == "__pool_model_id":
                    pool_model_id = str(value) if value else None
                    continue
                if value is not None:
                    attributes[name] = value
        parameters = normalized_model_config.get("parameters", {}) or {}
        allowed_parameter_names = {
            parameter.name for parameter in getattr(model_entity, "parameters", []) or []
            if getattr(parameter, "name", "")
        }
        if allowed_parameter_names:
            parameters = {
                name: value for name, value in parameters.items()
                if name in allowed_parameter_names
            }
        # 构造原生模型实例（如 ChatOpenAI）
        # 网络层兜底超时：探针每 60s 检测一次 token 活性，httpx 流式模式下每个 chunk
        # 会重置 read timeout，因此该值仅在模型完全静默时触发，作为探针的最后一道防线。
        # 优先级：模型配置（admin 模型池 attributes 的 timeout/request_timeout）>
        # 环境变量 LLM_REQUEST_TIMEOUT（首启兜底）> 内置 300s。
        # 历史实现为 env 优先并清除 request_timeout，会让管理员在模型配置里设的超时
        # 被 env 静默覆盖（与「系统配置统一走 admin」冲突），已反转为模型配置优先。
        if attributes.get("timeout") is None and attributes.get("request_timeout") is None:
            raw_timeout = os.getenv("LLM_REQUEST_TIMEOUT", "").strip()
            try:
                attributes["timeout"] = float(raw_timeout) if raw_timeout else 300.0
            except (TypeError, ValueError):
                attributes["timeout"] = 300.0
        # 注入浏览器 UA：部分供应商网关（如 Cloudflare 风控）会拦截 Python-urllib 等
        # 默认 UA 并返回 403/1010，带浏览器 UA 可正常访问（实测 opencode.ai 必需）
        attributes.setdefault("default_headers", {})
        attributes["default_headers"].setdefault(
            "User-Agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        )
        # provider 级自定义请求头（model_provider_config.extra_headers，admin 可配）：
        # 补充进 default_headers（模型级同名头优先，故用 setdefault）；值中的
        # {session_id} 替换为进程级稳定会话标识。供应商特殊头在配置中声明，
        # 不再为新供应商加代码分支（替代历史上的 `provider == "opencode"` 硬编码）。
        for header_name, header_value in dict(getattr(provider_entity, "extra_headers", None) or {}).items():
            if not header_name:
                continue
            if isinstance(header_value, str) and "{session_id}" in header_value:
                header_value = header_value.replace("{session_id}", _PROVIDER_SESSION_ID)
            attributes["default_headers"].setdefault(header_name, header_value)
        instance = model_class(
            **attributes,
            **parameters,
        )
        # 用 RuntimeFallbackLanguageModelProxy 包装，使其继承 BaseLanguageModel 的
        # features/metadata/convert_to_human_message/get_pricing 等方法和字段
        features_source = list(getattr(model_entity, "features", []) or [])
        metadata_source = dict(getattr(model_entity, "metadata", {}) or {})
        try:
            return RuntimeFallbackLanguageModelProxy.from_model(
                instance,
                fallback_loader=lambda: instance,
                requested_model_config=normalized_model_config,
                runtime_fallback_enabled=False,
                features_source=features_source,
                metadata_source=metadata_source,
                credential_key_id=credential_key_id,
                pool_model_id=pool_model_id,
            )
        except Exception:
            # 包装失败时回退到直接注入方式
            try:
                object.__setattr__(instance, "features", features_source)
            except Exception:
                pass
            try:
                object.__setattr__(instance, "metadata", metadata_source)
            except Exception:
                pass
            return instance

    def _get_model_entity_or_none(self, model_config: dict[str, Any] | None) -> Any:
        """安全获取模型实体，失败时返回 None。"""
        if not model_config:
            return None
        try:
            _, model_entity, _ = self._load_model_components(model_config)
            return model_entity
        except Exception:
            return None

    @classmethod
    def _normalize_model_ref(cls, model_config: dict[str, Any] | None) -> dict[str, Any]:
        """抽取 provider/model 作为统一模型引用。"""
        normalized_model_config = deepcopy(model_config or {})
        return {
            "provider": str(normalized_model_config.get("provider", "")).strip(),
            "model": str(normalized_model_config.get("model", "")).strip(),
        }

    def _resolve_image_request_policy(self) -> str:
        """解析图片请求策略。

        优先级：admin 全局控制配置 image_request_policy.policy > 环境变量
        IMAGE_REQUEST_POLICY（首启兜底）> 默认 strict。

        历史实现为「环境变量优先」，导致管理员在 admin 改策略后运行时不生效
        （Flask 配置默认值 "strict" 会一直压住 admin 配置）；按「系统配置统一走
        admin」规则反转为 admin 优先，env 仅作首启兜底。
        """
        admin_policy = str(
            _global_control_config("image_request_policy").get("policy", "") or ""
        ).strip().lower()
        if admin_policy in {self.IMAGE_REQUEST_POLICY_STRICT, self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE}:
            return admin_policy
        env_policy = str(self._get_config_value("IMAGE_REQUEST_POLICY", "") or "").strip().lower()
        if env_policy in {self.IMAGE_REQUEST_POLICY_STRICT, self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE}:
            return env_policy
        return self.IMAGE_REQUEST_POLICY_STRICT

    def _resolve_fallback_model_config(
        self,
        requested_model_config: dict[str, Any],
    ) -> dict[str, Any] | None:
        """解析视觉兜底模型配置。

        优先级：admin 全局控制配置 vision_fallback（provider/model）> 环境变量
        VISION_FALLBACK_PROVIDER/MODEL（首启兜底）。
        """
        vision_cfg = _global_control_config("vision_fallback")
        provider_name = str(
            vision_cfg.get("provider", "")
            or self._get_config_value("VISION_FALLBACK_PROVIDER", "")
            or ""
        ).strip()
        model_name = str(
            vision_cfg.get("model", "")
            or self._get_config_value("VISION_FALLBACK_MODEL", "")
            or ""
        ).strip()
        if provider_name == "" or model_name == "":
            return None

        return {
            "provider": provider_name,
            "model": model_name,
            "parameters": deepcopy((requested_model_config or {}).get("parameters", {}) or {}),
        }

    def _build_capabilities(
        self,
        *,
        requested_model_config: dict[str, Any],
        effective_model_config: dict[str, Any],
        entrypoint: str,
        allow_image_input: bool,
        resolution_action: str,
        reason_code: str = "",
        fallback_model_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """构建统一的运行时能力描述。

        ``entrypoint`` 随能力一并回传（该能力报告所属的调用入口），供前端/排障
        定位「哪个入口的模型能力与图片策略」；图片策略本身已收敛为 admin 单点配置，
        不再按入口读环境变量。
        """
        effective_model_entity = self._get_model_entity_or_none(effective_model_config)
        requested_model_entity = self._get_model_entity_or_none(requested_model_config)
        fallback_model_entity = self._get_model_entity_or_none(fallback_model_config)
        policy = self._resolve_image_request_policy()

        effective_features = list(getattr(effective_model_entity, "features", []) or [])
        requested_features = list(getattr(requested_model_entity, "features", []) or [])
        fallback_features = list(getattr(fallback_model_entity, "features", []) or [])

        effective_supports_image = ModelFeature.IMAGE_INPUT.value in effective_features
        requested_supports_image = ModelFeature.IMAGE_INPUT.value in requested_features
        fallback_supports_image = ModelFeature.IMAGE_INPUT.value in fallback_features
        via_fallback = (
            resolution_action == "auto_upgrade"
            and self._normalize_model_ref(requested_model_config) != self._normalize_model_ref(effective_model_config)
        )

        image_input_enabled = allow_image_input and (
            requested_supports_image or (policy == self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE and fallback_supports_image)
        )

        message = ""
        if not allow_image_input:
            message = "当前入口暂不支持图片输入"
        elif requested_supports_image:
            message = "当前模型支持图片输入"
        elif via_fallback and effective_supports_image:
            message = "当前请求会自动升级到视觉模型处理图片"
        elif policy == self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE and not fallback_supports_image:
            message = "当前模型不支持图片输入，且未配置可用的视觉兜底模型"
        else:
            message = "当前模型不支持图片输入"

        return {
            "entrypoint": str(entrypoint or "").strip(),
            "requested_model": self._normalize_model_ref(requested_model_config),
            "effective_model": self._normalize_model_ref(effective_model_config),
            "features": effective_features,
            "requested_features": requested_features,
            "image_input": {
                "enabled": image_input_enabled,
                "via_fallback": via_fallback,
                "policy": policy,
                "requested_model_supports": requested_supports_image,
                "effective_model_supports": effective_supports_image,
                "fallback_model": self._normalize_model_ref(fallback_model_config) if fallback_model_config else None,
                "fallback_model_supports": fallback_supports_image,
                "reason_code": reason_code,
                "message": message,
            },
            "image_output": {
                "enabled": True,
                "reason_code": "IMAGE_OUTPUT_SUPPORTED",
            },
            "artifact_output": {
                "enabled": True,
                "reason_code": "ARTIFACT_OUTPUT_SUPPORTED",
            },
        }

    def describe_runtime_capabilities(
        self,
        model_config: dict[str, Any],
        *,
        entrypoint: str,
        allow_image_input: bool = True,
    ) -> dict[str, Any]:
        """描述入口在当前模型配置下的有效能力。"""
        normalized_model_config = deepcopy(model_config or {}) or self.get_default_model_config()
        fallback_model_config = self._resolve_fallback_model_config(normalized_model_config)
        effective_model_config = normalized_model_config
        resolution_action = "passthrough"

        requested_model_entity = self._get_model_entity_or_none(normalized_model_config)
        if requested_model_entity is None:
            effective_model_config = self.get_default_model_config()

        if allow_image_input:
            requested_model_entity = self._get_model_entity_or_none(effective_model_config)
            requested_supports_image = ModelFeature.IMAGE_INPUT.value in list(
                getattr(requested_model_entity, "features", []) or []
            )
            fallback_model_entity = self._get_model_entity_or_none(fallback_model_config)
            fallback_supports_image = ModelFeature.IMAGE_INPUT.value in list(
                getattr(fallback_model_entity, "features", []) or []
            )
            if not requested_supports_image and fallback_supports_image:
                resolution_action = "auto_upgrade"
                effective_model_config = fallback_model_config or effective_model_config

        return self._build_capabilities(
            requested_model_config=normalized_model_config,
            effective_model_config=effective_model_config,
            entrypoint=entrypoint,
            allow_image_input=allow_image_input,
            resolution_action=resolution_action,
            fallback_model_config=fallback_model_config,
        )

    def resolve_runtime_language_model(
        self,
        model_config: dict[str, Any],
        *,
        image_urls: list[str] | None = None,
        entrypoint: str,
        allow_image_input: bool = True,
        tier: str | None = None,
        use_async_class: bool = False,
    ) -> RuntimeModelResolution:
        """解析运行时要使用的语言模型，并在必要时执行图片能力兜底。

        use_async_class=True 时实例化 AsyncChatOpenAI 等 async 模型类，
        供 asyncio 执行链路使用（解析逻辑与同步路径完全一致）。
        """
        normalized_model_config = deepcopy(model_config or {}) or self.get_default_model_config()
        fallback_model_config = self._resolve_fallback_model_config(normalized_model_config)
        image_urls = image_urls or []

        try:
            key_overrides = self._try_load_key_overrides_for_config(normalized_model_config)
            if use_async_class:
                llm = self._instantiate_async_language_model(normalized_model_config, attribute_overrides=key_overrides)
            else:
                llm = self._instantiate_language_model(normalized_model_config, attribute_overrides=key_overrides)
            effective_model_config = normalized_model_config
        except Exception:
            llm = self.load_default_language_model()
            effective_model_config = self.get_default_model_config()

        if not image_urls:
            if tier is not None:
                pool_resolution = self._try_resolve_pool_llm(tier, "chat")
                if pool_resolution is not None:
                    pool_llm, pool_model_config = pool_resolution
                    capabilities = self._build_capabilities(
                        requested_model_config=normalized_model_config,
                        effective_model_config=pool_model_config,
                        entrypoint=entrypoint,
                        allow_image_input=allow_image_input,
                        resolution_action="passthrough",
                        fallback_model_config=fallback_model_config,
                    )
                    return RuntimeModelResolution(
                        llm=self._wrap_runtime_fallback_model(
                            pool_llm,
                            pool_model_config,
                            tier=str(pool_model_config.get("__tier_effective") or "") or None,
                        ),
                        requested_model_config=normalized_model_config,
                        effective_model_config=pool_model_config,
                        capabilities=capabilities,
                        resolution_action="pool",
                    )
            capabilities = self._build_capabilities(
                requested_model_config=normalized_model_config,
                effective_model_config=effective_model_config,
                entrypoint=entrypoint,
                allow_image_input=allow_image_input,
                resolution_action="passthrough",
                fallback_model_config=fallback_model_config,
            )
            return RuntimeModelResolution(
                llm=self._wrap_runtime_fallback_model(llm, effective_model_config),
                requested_model_config=normalized_model_config,
                effective_model_config=effective_model_config,
                capabilities=capabilities,
                resolution_action="passthrough",
            )

        if not allow_image_input:
            capabilities = self._build_capabilities(
                requested_model_config=normalized_model_config,
                effective_model_config=effective_model_config,
                entrypoint=entrypoint,
                allow_image_input=False,
                resolution_action="reject",
                reason_code="IMAGE_INPUT_DISABLED_FOR_ENTRYPOINT",
                fallback_model_config=fallback_model_config,
            )
            raise ValidateErrorException(
                "当前入口暂不支持图片输入，请移除图片后重试",
                data=capabilities,
                reason_code="IMAGE_INPUT_DISABLED_FOR_ENTRYPOINT",
            )

        if ModelFeature.IMAGE_INPUT.value in llm.features:
            capabilities = self._build_capabilities(
                requested_model_config=normalized_model_config,
                effective_model_config=effective_model_config,
                entrypoint=entrypoint,
                allow_image_input=True,
                resolution_action="passthrough",
                fallback_model_config=fallback_model_config,
            )
            return RuntimeModelResolution(
                llm=self._wrap_runtime_fallback_model(llm, effective_model_config),
                requested_model_config=normalized_model_config,
                effective_model_config=effective_model_config,
                capabilities=capabilities,
                resolution_action="passthrough",
            )

        if self._resolve_image_request_policy() == self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE and fallback_model_config:
            fallback_key_overrides = self._try_load_key_overrides_for_config(fallback_model_config)
            if use_async_class:
                fallback_llm = self._instantiate_async_language_model(
                    fallback_model_config, attribute_overrides=fallback_key_overrides
                )
            else:
                fallback_llm = self._instantiate_language_model(
                    fallback_model_config, attribute_overrides=fallback_key_overrides
                )
            if ModelFeature.IMAGE_INPUT.value in fallback_llm.features:
                capabilities = self._build_capabilities(
                    requested_model_config=normalized_model_config,
                    effective_model_config=fallback_model_config,
                    entrypoint=entrypoint,
                    allow_image_input=True,
                    resolution_action="auto_upgrade",
                    fallback_model_config=fallback_model_config,
                )
                fallback_llm = self._wrap_runtime_fallback_model(fallback_llm, fallback_model_config)
                return RuntimeModelResolution(
                    llm=fallback_llm,
                    requested_model_config=normalized_model_config,
                    effective_model_config=fallback_model_config,
                    capabilities=capabilities,
                    resolution_action="auto_upgrade",
                )

        reason_code = "IMAGE_INPUT_UNSUPPORTED"
        if self._resolve_image_request_policy() == self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE and not fallback_model_config:
            reason_code = "VISION_FALLBACK_NOT_CONFIGURED"
        elif self._resolve_image_request_policy() == self.IMAGE_REQUEST_POLICY_AUTO_UPGRADE:
            reason_code = "VISION_FALLBACK_UNSUPPORTED"

        capabilities = self._build_capabilities(
            requested_model_config=normalized_model_config,
            effective_model_config=effective_model_config,
            entrypoint=entrypoint,
            allow_image_input=True,
            resolution_action="reject",
            reason_code=reason_code,
            fallback_model_config=fallback_model_config,
        )
        raise ValidateErrorException(
            "当前模型不支持图片输入，请切换到支持视觉的模型或配置视觉兜底模型后重试",
            data=capabilities,
            reason_code=reason_code,
        )

    def _try_load_key_overrides_for_config(self, model_config: dict[str, Any]) -> dict[str, Any] | None:
        """根据 model_config 中的 provider+model 从数据库加载对应 key，返回 attribute_overrides。

        当用户配置了 provider+model 但系统未通过 pool 路径加载 key 时，
        需要主动从 model_key_config 表加载并解密 key，避免 api_key 为空导致 401。
        """
        try:
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService
            from internal.model.resource_pool_entity import ResourcePoolConfig

            provider = (model_config or {}).get("provider", "")
            model_name = (model_config or {}).get("model", "")
            if not provider or not model_name:
                return None

            pool_service = RuntimeModelPoolService(db=self.db)
            # 按 provider + model_name 精确查找模型池记录
            model_record = (
                pool_service._session()
                .query(ResourcePoolConfig)
                .filter(
                    ResourcePoolConfig.provider == provider,
                    ResourcePoolConfig.model_name == model_name,
                    ResourcePoolConfig.status == "active",
                )
                .first()
            )
            if model_record is None:
                return None

            key = pool_service.select_key(model_record.id)
            if key is None:
                return None

            llm_config = pool_service.build_llm_config(model_record, key)
            overrides: dict[str, Any] = {}
            api_key = llm_config.get("api_key")
            if api_key:
                overrides["api_key"] = api_key
            base_url = llm_config.get("base_url")
            if base_url:
                overrides["base_url"] = base_url
            # 保留键：供代理记录「哪个 Key/模型」失败并做 Key 池轮换。
            # _instantiate_model 会剥离它们，不会传给模型构造器。
            if overrides:
                overrides["__credential_key_id"] = str(getattr(key, "id", "") or "")
                overrides["__pool_model_id"] = str(getattr(model_record, "id", "") or "")
            return overrides if overrides else None
        except Exception as exc:
            logger.warning("加载模型 key 失败，降级到默认行为: provider=%s model=%s error=%s",
                           (model_config or {}).get("provider"), (model_config or {}).get("model"), exc)
            return None

    @staticmethod
    def _select_pool_candidate(pool_service, primary, fallback_candidates):
        """在候选链里挑「有可用 Key」的模型，返回 (model, key) 或 (None, None)。

        2026-10-19 两处收口：
        ① **接线 `fallback_model_id`**：某模型无可用 Key 时，先按管理员在 `/admin/models`
           配的「回退模型」再试一个（只跳一跳，防链环）。此前该字段只有后台在写、运行时
           从不读取——管理员配了「A 不行自动换 B」却不生效。
        ② **复用已查到的 Key**：原实现选中后又 `select_key` 一次（同一条查询做两遍）。
        """
        for candidate in [primary] + list(fallback_candidates):
            if _is_model_in_cooldown(getattr(candidate, "id", "")):
                logger.info(
                    "模型处于故障冷却期，跳过候选 model=%s",
                    getattr(candidate, "model_name", ""),
                )
                continue
            key = pool_service.select_key(candidate.id)
            if key is not None:
                return candidate, key
            fallback_id = str(getattr(candidate, "fallback_model_id", "") or "").strip()
            if not fallback_id or fallback_id == str(candidate.id):
                continue
            fallback_model = pool_service.get_model(fallback_id)
            if fallback_model is None or str(getattr(fallback_model, "status", "")) != "active":
                continue
            fallback_key = pool_service.select_key(fallback_model.id)
            if fallback_key is None:
                continue
            logger.info(
                "模型 %s 无可用 Key，按 fallback_model_id 切到 %s",
                getattr(candidate, "model_name", ""),
                getattr(fallback_model, "model_name", ""),
            )
            return fallback_model, fallback_key
        return None, None

    def _try_resolve_pool_llm(self, tier: str, model_type: str | None = None) -> tuple[BaseLanguageModel, dict[str, Any]] | None:
        """尝试从 admin 模型池解析运行时模型与 Key，失败或无配置时返回 None。

        档位解析统一走 ``RuntimeModelPoolService.resolve_dispatch_tier``（单一权威）：
        请求档位没有 active 模型时**显式降级**并在日志里给出证据，绝不静默把
        tier2 的请求伪装成 tier2 成功、实际却跑 tier1 模型。
        """
        try:
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            pool_service = RuntimeModelPoolService(db=self.db)
            resolution = pool_service.resolve_dispatch_tier(tier, model_type or "chat")
            if not resolution.effective_tier:
                logger.warning(
                    "模型池档位不可用，跳过池解析 requested_tier=%s reason=%s",
                    resolution.requested_tier,
                    resolution.reason,
                )
                return None
            primary, fallback_candidates = pool_service.select_model_with_fallback(
                resolution.effective_tier, model_type
            )
            if primary is None:
                logger.warning(
                    "模型池档位已解析但无候选模型 requested_tier=%s effective_tier=%s",
                    resolution.requested_tier,
                    resolution.effective_tier,
                )
                return None
            # 优先选择有可用 key 的模型：primary 无 key 时遍历候选链。
            # 全部无 key 时返回 None，交由上层走默认模型兜底路径，
            # 避免实例化无 key 模型导致调用时返回非 JSON 报错。
            selected, selected_key = self._select_pool_candidate(
                pool_service, primary, fallback_candidates
            )
            if selected is None:
                logger.warning(
                    "模型池 tier=%s（请求 tier=%s）无可用 key 的模型，跳过池解析",
                    resolution.effective_tier,
                    resolution.requested_tier,
                )
                return None
            pool_model_config = {
                "provider": selected.provider,
                "model": selected.model_name,
                "parameters": {},
                # 档位解析证据：随 effective_model_config 透传给调用方/排障链路，
                # 用于核对「请求档位 vs 实际执行档位」是否一致。
                "__tier_requested": resolution.requested_tier,
                "__tier_effective": resolution.effective_tier,
                "__tier_degraded": resolution.degraded,
            }
            if resolution.degraded:
                pool_model_config["__tier_degradation_reason"] = resolution.reason
            key = selected_key
            attribute_overrides: dict[str, Any] | None = None
            llm_parameters: dict[str, Any] = {}
            if key is not None:
                llm_config = pool_service.build_llm_config(selected, key)
                llm_parameters = llm_config.get("parameters") or {}
                attribute_overrides = {}
                api_key = llm_config.get("api_key")
                if api_key:
                    attribute_overrides["api_key"] = api_key
                base_url = llm_config.get("base_url")
                if base_url:
                    attribute_overrides["base_url"] = base_url
                attribute_overrides["__credential_key_id"] = str(getattr(key, "id", "") or "")
                attribute_overrides["__pool_model_id"] = str(getattr(selected, "id", "") or "")
                if not attribute_overrides:
                    attribute_overrides = None
            # 透传输出长度上限（build_llm_config 按 max_output_tokens 注入 max_tokens）
            pool_model_config["parameters"] = llm_parameters
            pool_llm = self._instantiate_language_model(pool_model_config, attribute_overrides=attribute_overrides)
            return pool_llm, pool_model_config
        except Exception as exc:
            logger.warning("模型池解析失败: tier=%s error=%s", tier, exc)
            return None

    def _wrap_runtime_fallback_model(
        self,
        llm: BaseLanguageModel,
        model_config: dict[str, Any],
        tier: str | None = None,
    ) -> BaseLanguageModel:
        """为文本模型添加运行时故障转移代理（所有入口的统一包装点）。

        与历史实现的区别：
        - **不再跳过默认模型**：默认模型同样可能 Key 过期/被下线，必须可转移；
        - 同一模型配置启用 **Key 池轮换**（``key_variant_loader``）；
        - 候选链覆盖「同档位 → 同价位 → 其他 active chat 模型」；
        - 失败事件通过 ``failure_reporter`` 写入 admin 观测。
        """
        if tier is None:
            tier = str(model_config.get("__tier_effective") or "").strip() or None
        candidate_loader = self._build_pool_candidate_loader(
            model_config=model_config,
            tier=tier,
        )
        return self._apply_runtime_failover(
            llm,
            model_config,
            candidate_loader=candidate_loader,
            allow_candidate_chain=True,
        )

    def _wrap_candidate_model(
        self,
        llm: BaseLanguageModel,
        model_config: dict[str, Any],
    ) -> BaseLanguageModel:
        """包装候选模型：保留 Key 轮换，但**不再挂候选链**。

        为什么：候选自身再挂候选链会形成 A→B→A 的环（每个层级都重新加载整池），
        故障时可能反复撞同一个坏模型。候选链统一由最外层代理负责，层级只有两层。
        """
        return self._apply_runtime_failover(
            llm,
            model_config,
            candidate_loader=None,
            allow_candidate_chain=False,
        )

    def _apply_runtime_failover(
        self,
        llm: BaseLanguageModel,
        model_config: dict[str, Any],
        *,
        candidate_loader: Callable[[], list[Any]] | None,
        allow_candidate_chain: bool,
    ) -> BaseLanguageModel:
        requested_ref = _normalize_model_ref(model_config)
        credential_key_id = (
            getattr(llm, "_credential_key_id", None)
            if isinstance(llm, RuntimeFallbackLanguageModelProxy)
            else None
        )
        key_variant_loader = self._build_key_variant_loader(
            model_config,
            exclude_key_id=credential_key_id,
        )
        retry_attempts = _runtime_retry_attempts()

        # 已经包装过：只更新兜底相关字段，避免再次 from_model 造成双重包装
        # （_build_soft_timeout_model 克隆内层 proxy 时会产生 _primary_model 损坏的副本）。
        if isinstance(llm, RuntimeFallbackLanguageModelProxy):
            object.__setattr__(llm, "_fallback_loader", self.load_default_language_model)
            object.__setattr__(llm, "_requested_model_config", deepcopy(model_config or {}))
            object.__setattr__(llm, "_requested_model_ref", requested_ref)
            object.__setattr__(llm, "_effective_model_ref", dict(requested_ref))
            object.__setattr__(llm, "_runtime_fallback_enabled", True)
            object.__setattr__(llm, "_retry_attempts", retry_attempts)
            object.__setattr__(llm, "_failure_reporter", self._report_model_failover)
            object.__setattr__(llm, "_key_variant_loader", key_variant_loader)
            object.__setattr__(llm, "_key_variants", [])
            if credential_key_id is not None:
                object.__setattr__(llm, "_credential_key_id", credential_key_id)
            if allow_candidate_chain and candidate_loader is not None:
                object.__setattr__(llm, "_candidate_loader", candidate_loader)
                object.__setattr__(llm, "_candidate_models", [])
            return llm

        return RuntimeFallbackLanguageModelProxy.from_model(
            llm,
            fallback_loader=self.load_default_language_model,
            requested_model_config=model_config,
            runtime_fallback_enabled=True,
            features_source=list(getattr(llm, "features", []) or []),
            metadata_source=dict(getattr(llm, "metadata", {}) or {}),
            candidate_loader=candidate_loader if allow_candidate_chain else None,
            key_variant_loader=key_variant_loader,
            failure_reporter=self._report_model_failover,
            credential_key_id=credential_key_id,
            retry_attempts=retry_attempts,
        )

    def _build_key_variant_loader(
        self,
        model_config: dict[str, Any],
        *,
        exclude_key_id: str | None = None,
    ) -> Callable[[], list[Any]] | None:
        """构造「同模型、其他 Key」的懒加载器（Key 池轮换）。

        只替换 api_key/base_url，不改变 provider/model/参数；每个变体都带
        ``__credential_key_id``，代理失败时可把具体 Key 记入熔断。
        """
        if not self._runtime_fallback_candidate_enabled():
            return None
        provider = str((model_config or {}).get("provider", "") or "").strip()
        model_name = str((model_config or {}).get("model", "") or "").strip()
        if not provider or not model_name:
            return None
        normalized_model_config = deepcopy(model_config or {})

        def _loader() -> list[Any]:
            try:
                from internal.model.resource_pool_entity import ResourcePoolConfig
                from internal.service.runtime_model_pool_service import RuntimeModelPoolService

                pool_service = RuntimeModelPoolService(
                    db=self.db, language_model_manager=self.language_model_manager
                )
                model_record = (
                    pool_service._session()
                    .query(ResourcePoolConfig)
                    .filter(
                        ResourcePoolConfig.provider == provider,
                        ResourcePoolConfig.model_name == model_name,
                        ResourcePoolConfig.status == "active",
                    )
                    .first()
                )
                if model_record is None:
                    return []
                loaded: list[Any] = []
                for key in pool_service.get_keys_for_model(model_record.id):
                    if exclude_key_id and str(getattr(key, "id", "")) == str(exclude_key_id):
                        continue
                    llm_config = pool_service.build_llm_config(model_record, key)
                    overrides: dict[str, Any] = {}
                    api_key = llm_config.get("api_key")
                    if api_key:
                        overrides["api_key"] = api_key
                    base_url = llm_config.get("base_url")
                    if base_url:
                        overrides["base_url"] = base_url
                    overrides["__credential_key_id"] = str(getattr(key, "id", "") or "")
                    overrides["__pool_model_id"] = str(getattr(model_record, "id", "") or "")
                    candidate_llm = self._instantiate_model(
                        normalized_model_config,
                        attribute_overrides=overrides,
                        use_async_class=False,
                    )
                    loaded.append(candidate_llm)
                    if len(loaded) >= 3:
                        break
                return loaded
            except Exception:
                logger.warning(
                    "加载同模型其他 Key 失败 provider=%s model=%s",
                    provider,
                    model_name,
                    exc_info=True,
                )
                return []

        return _loader

    def _report_model_failover(self, event: dict[str, Any]) -> None:
        """把运行时故障转移写入 admin 观测 + 更新 Key 池健康度。

        观测口径（与既有 `/admin/routing-logs` 完全一致）：
        - 成功转移：``status=fallback``，``fallback_reason=model_unavailable:<错误>``；
        - 全部失败：``status=failed``；
        - ``model_selection.attempts`` 记录每一跳的 provider/model/key/错误/重试次数。
        没有请求上下文（account_id）时只写日志，不写 routing_log（外键非空）。
        """
        attempts = event.get("attempts") or []
        if not attempts:
            return
        requested = event.get("requested") or {}
        effective = event.get("effective") or {}
        last_failure = next(
            (item for item in reversed(attempts) if not item.get("success")), {}
        )
        reason = "model_unavailable:{}".format(
            last_failure.get("error_type") or "error"
        )
        if last_failure.get("status_code"):
            reason = f"{reason}:{last_failure['status_code']}"
        logger.warning(
            "模型运行时故障转移: outcome=%s requested=%s/%s effective=%s/%s attempts=%d error=%s",
            event.get("outcome"),
            requested.get("provider"),
            requested.get("model"),
            effective.get("provider"),
            effective.get("model"),
            len(attempts),
            last_failure.get("error_type"),
        )

        # 1) Key 池健康度：失败 Key 立即熔断（鉴权类）或累计失败；成功 Key 记成功。
        try:
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            pool_service = RuntimeModelPoolService(db=self.db)
            for attempt in attempts:
                key_id = attempt.get("key_id")
                if not key_id:
                    continue
                if attempt.get("success"):
                    pool_service.record_key_success(key_id)
                else:
                    pool_service.record_key_failure(
                        key_id, immediate=bool(attempt.get("immediate"))
                    )
            effective_key_id = effective.get("key_id")
            if effective_key_id:
                pool_service.record_key_success(effective_key_id)
        except Exception:
            logger.warning("更新 Key 池健康度失败（不影响业务）", exc_info=True)

        # 2) admin 观测：仅在有请求上下文时落 routing_log，避免伪造 account_id。
        from internal.service.model_failover_context import get_model_failover_context

        context = get_model_failover_context()
        if context is None or context.account_id is None:
            return
        try:
            with _ensure_app_context():
                from internal.service.routing_log_service import RoutingLogService

                status = "fallback" if str(event.get("outcome", "")).startswith("recovered") else "failed"
                effective_provider = str(effective.get("provider") or "")
                effective_model_name = str(effective.get("model") or "")
                requested_provider = str(requested.get("provider") or "")
                requested_model_name = str(requested.get("model") or "")
                display_provider = effective_provider or requested_provider
                display_model = effective_model_name or requested_model_name
                RoutingLogService(db=self.db).record(
                    account_id=UUID(str(context.account_id)),
                    message_id=_uuid_or_none(context.message_id),
                    routing_decision={
                        "execution_mode": context.entrypoint or "runtime_model_call",
                        "model_failover": event.get("outcome"),
                    },
                    agent_candidates=[],
                    filtered_out_agents=[],
                    tool_candidates=[],
                    filtered_out_tools=[],
                    knowledge_hits=[],
                    billing_events=[],
                    status=status,
                    model_selection={
                        # model_id 供 admin 路由日志列表/筛选直接展示；
                        # 没有它时故障行在「模型」列显示为「—」，运维无法一眼看出换了哪个模型。
                        "model_id": (
                            f"{display_provider}/{display_model}"
                            if display_provider and display_model
                            else display_model
                        ),
                        "model_display_name": display_model,
                        "execution_model": display_model,
                        "requested": requested,
                        "effective": effective,
                        "attempts": attempts,
                    },
                    key_usage={
                        "failed_key_ids": [
                            item.get("key_id")
                            for item in attempts
                            if not item.get("success") and item.get("key_id")
                        ],
                        "effective_key_id": effective.get("key_id"),
                    },
                    fallback_reason=reason[:255],
                    latency_ms=int(event.get("latency_ms") or 0),
                    invoke_from=context.invoke_from,
                )
        except Exception:
            logger.warning("写入模型故障观测记录失败（不影响业务）", exc_info=True)

    def _build_pool_candidate_loader(
        self,
        model_config: dict[str, Any],
        tier: str | None = None,
    ) -> Callable[[], list[Any]] | None:
        """构造运行时故障转移的候选模型懒加载器。

        候选顺序（由近到远，任何一跳有可用 Key 才纳入）：
        1. 同档位、同类型（chat）：同 provider 优先，保留 priority+成本顺序；
        2. 同价位：跨档位但售价参考值在 0.5×~2× 区间内，按价格接近度排序；
        3. 其他 active chat 模型：兜底可用性（宁可降级/升档，也不阻塞用户）。

        返回的 loader 每次调用实时读库（模型/Key 状态变更立即生效），返回已实例化
        的 LLM 列表（已排除当前 provider+model、无可用 Key 的模型）。模型池不可用时
        返回 None，代理退化为「Key 轮换 → 默认模型」两跳。
        """
        if not self._runtime_fallback_candidate_enabled():
            return None
        try:
            from internal.service.runtime_model_pool_service import (
                DEFAULT_TIER,
                RuntimeModelPoolService,
                canonical_tier_code,
            )

            pool_service = RuntimeModelPoolService(db=self.db, language_model_manager=self.language_model_manager)
        except Exception:
            logger.warning("构造模型池候选加载器失败，退化为默认模型兜底", exc_info=True)
            return None

        requested_ref = _normalize_model_ref(model_config)
        # 解析当前模型在模型池中的真实档位（保证「同档」精确匹配）；
        # 查不到时回退到显式 tier 或统一默认档位
        effective_tier = canonical_tier_code(tier) or canonical_tier_code(
            model_config.get("__tier_effective")
        )
        model_type = "chat"
        if not effective_tier:
            effective_tier = self._lookup_pool_tier(requested_ref, pool_service)
        if not effective_tier:
            effective_tier = DEFAULT_TIER

        def _loader() -> list[Any]:
            current_provider = requested_ref["provider"]
            current_model = requested_ref["model"]
            try:
                all_models = pool_service.get_active_models(None, model_type)
            except Exception:
                logger.warning("模型池候选解析失败，跳过候选轮换 tier=%s", effective_tier, exc_info=True)
                return []

            # ① 同档位（priority+成本排序由 select_model_with_fallback 保证）
            same_tier: list[Any] = []
            try:
                primary, candidates = pool_service.select_model_with_fallback(effective_tier, model_type)
                if primary is not None:
                    same_tier.append(primary)
                same_tier.extend(candidates or [])
            except Exception:
                logger.warning("同档候选解析失败，继续尝试同价位/跨档候选", exc_info=True)

            # 同 provider 优先：故障转移时先换「同一提供商」的其他型号（尽量贴近
            # 原 provider 的上下文缓存命名空间，同模型前缀可继续命中自动缓存）。
            same_tier.sort(
                key=lambda m: (
                    0 if str(getattr(m, "provider", "")) == current_provider else 1,
                    0 - int(getattr(m, "priority", 0) or 0),
                    self._model_price_reference(m),
                )
            )

            # ② 同价位：跨档位但价格接近，避免「为了可用直接跳到最贵档」
            requested_model = next(
                (
                    m
                    for m in all_models
                    if str(getattr(m, "provider", "")) == current_provider
                    and str(getattr(m, "model_name", "")) == current_model
                ),
                None,
            )
            base_price = self._model_price_reference(requested_model)
            price_band: list[Any] = []
            if base_price > 0:
                price_band = [
                    m
                    for m in all_models
                    if self._model_price_reference(m) > 0
                    and 0.5 * base_price <= self._model_price_reference(m) <= 2.0 * base_price
                ]
                price_band.sort(
                    key=lambda m: (
                        abs(self._model_price_reference(m) - base_price),
                        0 if str(getattr(m, "provider", "")) == current_provider else 1,
                        0 - int(getattr(m, "priority", 0) or 0),
                    )
                )

            # ③ 其他 active chat 模型：最后的可用性兜底
            remaining = [
                m
                for m in all_models
                if not (
                    str(getattr(m, "provider", "")) == current_provider
                    and str(getattr(m, "model_name", "")) == current_model
                )
            ]
            remaining.sort(
                key=lambda m: (
                    0 if str(getattr(m, "provider", "")) == current_provider else 1,
                    0 - int(getattr(m, "priority", 0) or 0),
                    self._model_price_reference(m),
                )
            )

            # 统一去重（按模型 id）+ 排除当前模型 + 必须至少有一个可用 Key
            chain: list[Any] = []
            seen: set[str] = set()
            for pool_model in [*same_tier, *price_band, *remaining]:
                model_id = str(getattr(pool_model, "id", "") or "")
                provider = str(getattr(pool_model, "provider", "") or "")
                model_name = str(getattr(pool_model, "model_name", "") or "")
                if model_id and model_id in seen:
                    continue
                if provider == current_provider and model_name == current_model:
                    continue
                if _is_model_in_cooldown(model_id):
                    logger.info(
                        "候选模型处于故障冷却期，跳过 provider=%s model=%s",
                        provider,
                        model_name,
                    )
                    continue
                try:
                    if not pool_service.get_keys_for_model(pool_model.id):
                        logger.info(
                            "候选模型无可用 Key，跳过 provider=%s model=%s",
                            provider,
                            model_name,
                        )
                        continue
                except Exception:
                    continue
                seen.add(model_id or f"{provider}/{model_name}")
                chain.append(pool_model)
                if len(chain) >= 5:
                    break

            loaded: list[Any] = []
            for pool_model in chain:
                try:
                    candidate_llm = self._resolve_pool_model_as_llm(pool_model)
                except Exception:
                    logger.warning(
                        "实例化候选模型失败 provider=%s model=%s",
                        getattr(pool_model, "provider", ""),
                        getattr(pool_model, "model_name", ""),
                        exc_info=True,
                    )
                    continue
                if candidate_llm is not None:
                    loaded.append(candidate_llm)
            return loaded

        return _loader

    @staticmethod
    def _model_price_reference(model: Any) -> float:
        """模型售价参考值（元/1k 或元/次），用于「同价位」候选排序。

        取售价而非成本：故障转移是用户可感知的路由结果，应按售价贴近原模型；
        未配置输入/输出拆分价时回退旧的 price_per_1k_tokens。
        """
        if model is None:
            return 0.0
        pricing_mode = str(getattr(model, "pricing_mode", "token") or "token")
        if pricing_mode == "per_call":
            try:
                return float(getattr(model, "price_per_call", 0) or 0)
            except (TypeError, ValueError):
                return 0.0
        try:
            input_price = float(getattr(model, "input_price_per_1k_tokens", 0) or 0)
            output_price = float(getattr(model, "output_price_per_1k_tokens", 0) or 0)
        except (TypeError, ValueError):
            return 0.0
        if input_price <= 0 and output_price <= 0:
            try:
                return float(getattr(model, "price_per_1k_tokens", 0) or 0)
            except (TypeError, ValueError):
                return 0.0
        return input_price * 3 + output_price

    def _lookup_pool_tier(self, requested_ref: dict[str, str], pool_service: Any) -> str | None:
        """按 provider+model 反查当前模型在模型池中的档位（同档匹配精度）。"""
        try:
            from internal.model.resource_pool_entity import ResourcePoolConfig

            pool_model = (
                self.db.session.query(ResourcePoolConfig)
                .filter(
                    ResourcePoolConfig.provider == requested_ref["provider"],
                    ResourcePoolConfig.model_name == requested_ref["model"],
                    ResourcePoolConfig.status == "active",
                )
                .first()
            )
            if pool_model is not None and getattr(pool_model, "tier", None):
                return str(pool_model.tier)
        except Exception:
            logger.debug("反查当前模型档位失败，使用默认档位", exc_info=True)
        return None

    def _runtime_fallback_candidate_enabled(self) -> bool:
        """是否启用「同档候选轮换」：默认开启。

        admin 全局控制配置 runtime_fallback.enabled 优先（默认 True），
        其次环境变量 RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES 可关闭。
        """
        cfg = _runtime_fallback_config()
        if "enabled" in cfg:
            return cfg["enabled"]
        flag = os.getenv("RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES", "").strip()
        if flag:
            return flag.lower() not in ("0", "false", "off", "no")
        return True

    def _resolve_pool_model_as_llm(self, pool_model: Any) -> Any | None:
        """把模型池实体（ResourcePoolConfig）实例化为 LLM，并递归套运行时兜底代理。

        复用 _try_resolve_pool_llm 的实例化路径（provider/key/base_url 解析），
        使候选与主模型具备一致的运行参数与故障转移能力。
        """
        from internal.model.resource_pool_entity import ResourcePoolConfig

        if not isinstance(pool_model, ResourcePoolConfig):
            return None
        try:
            key_overrides = self._try_load_key_overrides_for_config(
                {"provider": pool_model.provider, "model": pool_model.model_name}
            )
            model_config: dict[str, Any] = {
                "provider": pool_model.provider,
                "model": pool_model.model_name,
            }
            llm = self._instantiate_model(
                model_config,
                attribute_overrides=key_overrides,
                use_async_class=False,
            )
            # 候选只保留 Key 轮换，不再递归挂候选链（避免 A→B→A 环）。
            return self._wrap_candidate_model(llm, model_config)
        except Exception:
            logger.warning(
                "实例化同档候选失败 provider=%s model=%s",
                getattr(pool_model, "provider", ""),
                getattr(pool_model, "model_name", ""),
                exc_info=True,
            )
            return None

    def get_language_model_icon(self, provider_name: str) -> tuple[bytes, str]:
        """根据传递的提供者名字获取提供商对应的图标信息

        新架构下 icon 数据从 DB 的 ModelProviderConfig.icon 字段读取，
        该字段存储的是图标 URL 或 base64 数据；若为空则抛 NotFoundException。
        """
        provider_entity = self.language_model_manager.get_or_load_provider(provider_name)
        icon_value = (provider_entity.icon or "").strip()
        if not icon_value:
            raise NotFoundException("该模型提供者未配置图标")

        # 如果 icon 是 URL（http/https），返回字节流形式的占位说明
        if icon_value.startswith(("http://", "https://")):
            # 返回 URL 本身的字节，由调用方决定如何处理
            return icon_value.encode("utf-8"), "text/plain"

        # 如果 icon 是 base64 data URI，直接返回原始字节
        if icon_value.startswith("data:"):
            # 解析 data URI: data:image/png;base64,xxxx
            header, _, data = icon_value.partition(",")
            mimetype = "application/octet-stream"
            if ";base64," in header:
                import base64
                try:
                    return base64.b64decode(data), mimetype
                except Exception:
                    pass
            return data.encode("utf-8"), mimetype

        # 其他情况视为纯文本图标标识
        return icon_value.encode("utf-8"), "text/plain"

    def load_language_model(self, model_config: dict[str, Any]) -> BaseLanguageModel:
        """根据传递的模型配置加载大语言模型，并返回其实例

        与 resolve_runtime_language_model（Agent 路径）保持一致，
        主动从 model_key_config 表加载并解密 key，避免 api_key 为空导致 401。
        工作流 LLM 节点通过此方法加载模型。
        """
        try:
            key_overrides = self._try_load_key_overrides_for_config(model_config)
            llm = self._instantiate_language_model(model_config, attribute_overrides=key_overrides)
        except Exception as _:
            return self.load_default_language_model()
        return self._wrap_runtime_fallback_model(llm, model_config)

    def load_default_language_model(self) -> BaseLanguageModel:
        """加载默认的大语言模型，在模型管理器中获取不到模型或者出错时使用默认模型进行兜底。

        所有路径都走数据库配置，无任何硬编码 provider/key。
        """
        # 优先尝试从模型池解析兜底模型（按 tier 升序取第一个 active chat 模型）
        try:
            pool_llm_result = self._try_resolve_pool_llm(_DEFAULT_FALLBACK_TIER, "chat")
            if pool_llm_result is not None:
                llm, _ = pool_llm_result
                return llm
        except Exception:
            logger.warning("模型池解析默认模型失败", exc_info=True)

        # 模型池无可用模型时，直接从数据库取任意 active 模型 + active key 构建实例
        # 不再回退到硬编码 deepseek/deepseek-chat
        from internal.core.language_model.model_class_registry import ModelClassRegistry
        from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
        from internal.model.model_provider_entity import ModelProviderConfig
        from internal.service.admin_model_pool_service import decrypt_key_value, normalize_provider_base_url

        model = self.db.session.query(ResourcePoolConfig).filter(
            ResourcePoolConfig.status == "active",
            ResourcePoolConfig.model_type == "chat",
        ).order_by(
            ResourcePoolConfig.priority.desc(),
            ResourcePoolConfig.created_at.asc(),
        ).first()
        if model is None:
            raise RuntimeError("无可用兜底模型，请在 admin 中配置模型池")
        provider_config = self.db.session.query(ModelProviderConfig).filter_by(name=model.provider).first()
        key = self.db.session.query(ModelKeyConfig).filter(
            ModelKeyConfig.provider == model.provider,
            ModelKeyConfig.status == "active",
        ).first()
        if key is None:
            raise RuntimeError(f"provider={model.provider} 无可用 key，请在 admin 中配置")

        model_class = ModelClassRegistry.resolve(
            model.compatible_api or "openai",
            model.model_type or "chat",
        )
        kwargs = {
            "model": model.model_name,
            "api_key": decrypt_key_value(key.key_value_encrypted),
            "temperature": 1,
            # 输出长度上限优先取模型池配置，未配置时兜底 8000
            "max_tokens": (model.max_output_tokens or 0) or 8000,
        }
        if provider_config and provider_config.default_base_url:
            kwargs["base_url"] = normalize_provider_base_url(
                provider_config.default_base_url,
                is_full_url=bool(getattr(provider_config, "is_full_url", False)),
            )
        raw_instance = model_class(**kwargs)
        # 用 RuntimeFallbackLanguageModelProxy 包装，确保具有
        # features/metadata/convert_to_human_message/get_pricing 等方法
        # 注意：ResourcePoolConfig 是 SQLAlchemy 模型，其 .metadata 是表元数据(MetaData)而非 dict
        safe_features: list[Any] = []
        try:
            raw_features = getattr(model, "features", None)
            if isinstance(raw_features, (list, tuple)):
                safe_features = list(raw_features)
        except Exception:
            pass
        safe_metadata: dict[str, Any] = {}
        try:
            raw_metadata = getattr(model, "metadata", None)
            if isinstance(raw_metadata, dict):
                safe_metadata = dict(raw_metadata)
        except Exception:
            pass
        try:
            return RuntimeFallbackLanguageModelProxy.from_model(
                raw_instance,
                fallback_loader=lambda: raw_instance,
                requested_model_config={
                    "provider": model.provider,
                    "model": model.model_name,
                },
                runtime_fallback_enabled=False,
                features_source=safe_features,
                metadata_source=safe_metadata,
            )
        except Exception:
            return raw_instance
