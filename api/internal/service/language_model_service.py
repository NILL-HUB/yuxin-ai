import logging
import os
import tiktoken
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any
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
    "BadRequestError",
    "AuthenticationError",
    "PermissionDeniedError",
    "NotFoundError",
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


def _is_retryable_runtime_error(exc: Exception) -> bool:
    """判断 LLM 运行时错误是否允许切换到文本兜底模型。"""
    retryable = getattr(exc, "retryable", None)
    if isinstance(retryable, bool):
        return retryable

    status_code = _extract_status_code(exc)
    if status_code is not None:
        if status_code in _RETRYABLE_STATUS_CODES:
            return True
        if 400 <= status_code < 500:
            return False

    exception_name = type(exc).__name__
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


class RuntimeFallbackLanguageModelProxy(BaseLanguageModel):
    """给文本模型调用加一层运行时兜底代理。

    故障转移顺序（同档同类型优先）：
    1. 当前模型/Key 重连 ``_retry_attempts`` 次（默认 5）；
    2. 仍失败时按调用方注入的 ``_candidate_loader`` 懒加载模型池中的
       「同档位、同类型」候选模型（RuntimeFallbackLanguageModelProxy）逐一尝试；
    3. 候选均失败或未注入候选时，回退到默认兜底模型（``_fallback_loader``）。
    """

    _model: Any = PrivateAttr()
    _primary_model: Any = PrivateAttr()
    _fallback_loader: Callable[[], BaseLanguageModel] = PrivateAttr()
    _fallback_model: BaseLanguageModel | None = PrivateAttr(default=None)
    _candidate_loader: Callable[[], list[Any]] | None = PrivateAttr(default=None)
    _candidate_models: list[Any] = PrivateAttr(default_factory=list)
    _candidate_cursor: int = PrivateAttr(default=0)
    _retry_attempts: int = PrivateAttr(default=1)
    _requested_model_config: dict[str, Any] = PrivateAttr(default_factory=dict)
    _requested_model_ref: dict[str, str] = PrivateAttr(default_factory=dict)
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
        retry_attempts: int = 1,
    ) -> "RuntimeFallbackLanguageModelProxy":
        instance = cls(
            features=list(getattr(model, "features", None) or features_source or []),
            metadata=deepcopy(getattr(model, "metadata", None) or metadata_source or {}),
        )
        object.__setattr__(instance, "_model", model)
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
        object.__setattr__(instance, "_candidate_cursor", 0)
        object.__setattr__(
            instance,
            "_retry_attempts",
            retry_attempts if isinstance(retry_attempts, int) and retry_attempts > 0 else 1,
        )
        object.__setattr__(instance, "_requested_model_config", deepcopy(requested_model_config or {}))
        object.__setattr__(instance, "_requested_model_ref", _normalize_model_ref(requested_model_config))
        object.__setattr__(instance, "_runtime_fallback_enabled", runtime_fallback_enabled)
        return instance

    def _get_fallback_model(self) -> BaseLanguageModel:
        """延迟加载文本兜底模型。"""
        if self._fallback_model is None:
            object.__setattr__(self, "_fallback_model", self._fallback_loader())
        return self._fallback_model

    def _load_candidates(self) -> list[Any]:
        """懒加载并缓存同档候选模型实例列表（供本轮调用后续传）。

        候选 loader 返回「模型实体」列表（如 ModelPoolConfig），由 language_model_service
        在注入 loader 时负责将其转换为可调用的 LLM 实例。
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

    def _can_fallback(self, input_value: Any, exc: Exception) -> bool:
        if not self._runtime_fallback_enabled:
            return False
        if _contains_image_input(input_value):
            return False
        return _is_retryable_runtime_error(exc)

    def _wrap_model(self, model: Any) -> Any:
        if not self._runtime_fallback_enabled:
            return model
        if isinstance(model, RuntimeFallbackLanguageModelProxy):
            return model
        if model is None:
            return model
        if not hasattr(model, "invoke") and not hasattr(model, "stream"):
            return model
        return RuntimeFallbackLanguageModelProxy.from_model(
            model,
            fallback_loader=self._fallback_loader,
            requested_model_config=self._requested_model_config,
            runtime_fallback_enabled=self._runtime_fallback_enabled,
            features_source=list(self.features or []),
            metadata_source=dict(self.metadata or {}),
            candidate_loader=self._candidate_loader,
            retry_attempts=self._retry_attempts,
        )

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
        input_value = args[0] if args else kwargs.get("input")
        # 1) 当前模型/Key 按预算重连
        attempt = 0
        while attempt < self._retry_attempts:
            attempt += 1
            try:
                method = getattr(object.__getattribute__(self, "_primary_model"), method_name)
                return method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "LLM 运行时%s失败（第 %d/%d 次重连），尝试同档候选/默认兜底: requested=%s error=%s",
                    method_name,
                    attempt,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
        # 2) 同档同类型候选模型轮换（每个候选各按其自身重试预算执行）
        for candidate in self._load_candidates():
            try:
                candidate_method = getattr(candidate, method_name)
                return candidate_method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "同档候选模型调用%s失败，尝试下一个候选/默认兜底: requested=%s error=%s",
                    method_name,
                    getattr(candidate, "_requested_model_ref", self._requested_model_ref),
                    exc,
                )
        # 3) 候选耗尽后回退默认模型
        fallback_method = getattr(self._get_fallback_model(), method_name)
        return fallback_method(*args, **kwargs)

    async def _acall_method_with_fallback(self, method_name: str, *args, **kwargs):
        input_value = args[0] if args else kwargs.get("input")
        # 1) 当前模型/Key 按预算重连
        attempt = 0
        while attempt < self._retry_attempts:
            attempt += 1
            try:
                method = getattr(object.__getattribute__(self, "_primary_model"), method_name)
                return await method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "LLM 运行时%s失败（第 %d/%d 次重连），尝试同档候选/默认兜底: requested=%s error=%s",
                    method_name,
                    attempt,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
        # 2) 同档同类型候选模型轮换（每个候选各按其自身重试预算执行）
        for candidate in self._load_candidates():
            try:
                candidate_method = getattr(candidate, method_name)
                return await candidate_method(*args, **kwargs)
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "同档候选模型调用%s失败，尝试下一个候选/默认兜底: requested=%s error=%s",
                    method_name,
                    getattr(candidate, "_requested_model_ref", self._requested_model_ref),
                    exc,
                )
        # 3) 候选耗尽后回退默认模型
        fallback_method = getattr(self._get_fallback_model(), method_name)
        return await fallback_method(*args, **kwargs)

    def invoke(self, *args, **kwargs):
        return self._call_method_with_fallback("invoke", *args, **kwargs)

    def stream(self, *args, **kwargs):
        input_value = args[0] if args else kwargs.get("input")
        # 1) 当前模型/Key 按预算重连（仅在完全未产出 chunk 时切换，避免重复推送）
        for _attempt in range(self._retry_attempts):
            yielded_any_chunk = False
            try:
                for chunk in object.__getattribute__(self, "_primary_model").stream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
                return
            except Exception as exc:
                if yielded_any_chunk or not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "LLM 运行时stream失败（第 %d/%d 次重连），尝试同档候选/默认兜底: requested=%s error=%s",
                    _attempt + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
        # 2) 同档同类型候选模型轮换
        for candidate in self._load_candidates():
            try:
                yield from candidate.stream(*args, **kwargs)
                return
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "同档候选模型调用stream失败，尝试下一个候选/默认兜底: requested=%s error=%s",
                    getattr(candidate, "_requested_model_ref", self._requested_model_ref),
                    exc,
                )
        # 3) 候选耗尽后回退默认模型
        yield from self._get_fallback_model().stream(*args, **kwargs)

    def generate_prompt(self, *args, **kwargs):
        return self._call_method_with_fallback("generate_prompt", *args, **kwargs)

    async def agenerate_prompt(self, *args, **kwargs):
        return await self._acall_method_with_fallback("agenerate_prompt", *args, **kwargs)

    async def ainvoke(self, *args, **kwargs):
        return await self._acall_method_with_fallback("ainvoke", *args, **kwargs)

    async def astream(self, *args, **kwargs):
        """async 流式调用（带运行时兜底）。"""
        input_value = args[0] if args else kwargs.get("input")
        # 1) 当前模型/Key 按预算重连（仅在完全未产出 chunk 时切换，避免重复推送）
        for _attempt in range(self._retry_attempts):
            yielded_any_chunk = False
            try:
                async for chunk in object.__getattribute__(self, "_primary_model").astream(*args, **kwargs):
                    yielded_any_chunk = True
                    yield chunk
                return
            except Exception as exc:
                if yielded_any_chunk or not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "LLM 运行时astream失败（第 %d/%d 次重连），尝试同档候选/默认兜底: requested=%s error=%s",
                    _attempt + 1,
                    self._retry_attempts,
                    self._requested_model_ref,
                    exc,
                )
        # 2) 同档同类型候选模型轮换
        for candidate in self._load_candidates():
            try:
                async for chunk in candidate.astream(*args, **kwargs):
                    yield chunk
                return
            except Exception as exc:
                if not self._can_fallback(input_value, exc):
                    raise
                logger.warning(
                    "同档候选模型调用astream失败，尝试下一个候选/默认兜底: requested=%s error=%s",
                    getattr(candidate, "_requested_model_ref", self._requested_model_ref),
                    exc,
                )
        # 3) 候选耗尽后回退默认模型
        async for chunk in self._get_fallback_model().astream(*args, **kwargs):
            yield chunk

    async def abatch(self, *args, **kwargs):
        return await self._acall_method_with_fallback("abatch", *args, **kwargs)

    def bind(self, *args, **kwargs):
        bound_model = object.__getattribute__(self, "_primary_model").bind(*args, **kwargs)
        return self._wrap_model(bound_model)

    def bind_tools(self, *args, **kwargs):
        bound_model = object.__getattribute__(self, "_primary_model").bind_tools(*args, **kwargs)
        return self._wrap_model(bound_model)

    def with_structured_output(self, *args, **kwargs):
        bound_model = object.__getattribute__(self, "_primary_model").with_structured_output(*args, **kwargs)
        return self._wrap_model(bound_model)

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

        从动态 model_pool_config 表中读取模型，
        使 AppConfig 选模型时能看到管理端配置的全部模型。
        """
        # 1.从数据库获取所有活跃模型，按 provider 分组
        from internal.model.model_pool_entity import ModelPoolConfig
        from internal.extension.database_extension import db

        dynamic_by_provider: dict[str, list[dict[str, Any]]] = {}
        try:
            dynamic_models = db.session.query(ModelPoolConfig).filter(
                ModelPoolConfig.status == "active",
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
                    "context_windows": (m.max_input_tokens or m.max_tokens or 0),
                    "max_output_tokens": (m.max_output_tokens or 0),
                    "attributes": {"tier": m.tier, "base_url": ""},
                    "metadata": {
                        "price_per_1k_tokens": str(m.price_per_1k_tokens),
                        "embedding_dimension": int(getattr(m, "embedding_dimension", 0) or 0),
                    },
                    "parameters": [],
                })
        except Exception:
            logger.warning("查询 model_pool_config 动态模型失败", exc_info=True)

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
        from internal.model.model_pool_entity import ModelPoolConfig

        query = self.db.session.query(ModelPoolConfig).filter_by(status="active")
        # 默认对话模型必须是 chat 类型：tier 为空时若不过滤，可能选中 embedding/rerank
        # 等非对话模型作为对话兜底，导致模型调用返回非 JSON 报错
        query = query.filter(ModelPoolConfig.model_type == "chat")
        if tier:
            query = query.filter(ModelPoolConfig.tier == tier)
        config = query.order_by(
            ModelPoolConfig.priority.desc(),
            ModelPoolConfig.created_at.asc(),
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

    def _load_provider_credentials_from_db(
        self,
        provider: str | None = None,
        model_type: str | None = None,
    ) -> dict[str, str]:
        """从数据库查询 provider 凭证。"""
        from internal.model.model_pool_entity import ModelKeyConfig, ModelPoolConfig
        from internal.model.model_provider_entity import ModelProviderConfig
        from internal.service.admin_model_pool_service import decrypt_key_value, normalize_provider_base_url

        if not provider and not model_type:
            return {}

        query = self.db.session.query(ModelPoolConfig).filter_by(status="active")
        if provider:
            query = query.filter(ModelPoolConfig.provider == provider)
        if model_type:
            query = query.filter(ModelPoolConfig.model_type == model_type)
        model_record = query.order_by(
            ModelPoolConfig.priority.desc(),
            ModelPoolConfig.created_at.asc(),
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
            from internal.model.model_pool_entity import ModelPoolConfig
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            text = str(model_id or "").strip()
            if not text:
                return None, "model_id 为空"
            svc = injector.get(LanguageModelService)
            try:
                target = (
                    svc.db.session.query(ModelPoolConfig)
                    .filter(str(ModelPoolConfig.id) == text, ModelPoolConfig.status == "active")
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
                llm, _config = result
                return llm
            # 降级到默认模型（也走 DB 配置，无硬编码）
            return svc.load_default_language_model()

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
            if not svc.is_feature_enabled(feature_key):
                raise FailException(f"公共 AI 功能已关闭: {feature_key}")

            # 1. 优先使用功能绑定的模型
            model_config = svc.get_feature_model_config(feature_key)
            if model_config is not None:
                llm = cls._instantiate_model_from_pool_config(model_config)
                if llm is not None:
                    svc.touch_last_called(feature_key)
                    return llm
                logger.warning("get_feature_model: 绑定模型实例化失败 feature_key=%s model=%s", feature_key, model_config.model_name)

            # 2. 回退到 fallback_tier（按 model_type 过滤，防止类型不匹配）
            fallback_tier = svc.get_feature_fallback_tier(feature_key)
            model_type = svc.get_feature_model_type(feature_key)
            llm = cls._get_runtime_chat_model_by_tier(fallback_tier, model_type)
            if llm is not None:
                svc.touch_last_called(feature_key)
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
        直接从功能绑定的 model_config_id 对应 ModelPoolConfig 记录读取凭证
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
                    # 覆盖 model 为功能绑定的具体模型
                    creds["model"] = model_config.model_name
                    return creds

            return {}

    @classmethod
    def _instantiate_model_from_pool_config(cls, model_config) -> object | None:
        """从 ModelPoolConfig 记录实例化 LLM。"""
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

            return svc._instantiate_language_model(config_dict, attribute_overrides=attribute_overrides)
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
        if attribute_overrides:
            for name, value in attribute_overrides.items():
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
                        llm=self._wrap_runtime_fallback_model(pool_llm, pool_model_config),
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
            from internal.model.model_pool_entity import ModelPoolConfig

            provider = (model_config or {}).get("provider", "")
            model_name = (model_config or {}).get("model", "")
            if not provider or not model_name:
                return None

            pool_service = RuntimeModelPoolService(db=self.db)
            # 按 provider + model_name 精确查找模型池记录
            model_record = (
                pool_service._session()
                .query(ModelPoolConfig)
                .filter(
                    ModelPoolConfig.provider == provider,
                    ModelPoolConfig.model_name == model_name,
                    ModelPoolConfig.status == "active",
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
        """尝试从 admin 模型池解析运行时模型与 Key，失败或无配置时返回 None。"""
        try:
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            pool_service = RuntimeModelPoolService(db=self.db)
            primary, fallback_candidates = pool_service.select_model_with_fallback(tier, model_type)
            if primary is None:
                return None
            # 优先选择有可用 key 的模型：primary 无 key 时遍历候选链。
            # 全部无 key 时返回 None，交由上层走默认模型兜底路径，
            # 避免实例化无 key 模型导致调用时返回非 JSON 报错。
            selected, selected_key = self._select_pool_candidate(
                pool_service, primary, fallback_candidates
            )
            if selected is None:
                logger.warning("模型池 tier=%s 无可用 key 的模型，跳过池解析", tier)
                return None
            pool_model_config = {
                "provider": selected.provider,
                "model": selected.model_name,
                "parameters": {},
            }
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
                if not attribute_overrides:
                    attribute_overrides = None
            # 透传输出长度上限（build_llm_config 按 max_output_tokens 注入 max_tokens）
            pool_model_config["parameters"] = llm_parameters
            pool_llm = self._instantiate_language_model(pool_model_config, attribute_overrides=attribute_overrides)
            return pool_llm, pool_model_config
        except Exception as exc:
            logger.warning("模型池解析失败: tier=%s error=%s", tier, exc)
            return None

    def invoke_with_model_pool_fallback(self, tier: str, messages: Any, **kwargs) -> Any:
        """通过模型池 + FallbackLLMWrapper 执行带故障转移的 LLM 调用。"""
        from internal.service.fallback_llm_wrapper import FallbackLLMWrapper
        from internal.service.runtime_model_pool_service import RuntimeModelPoolService

        wrapper = FallbackLLMWrapper(
            runtime_model_pool_service=RuntimeModelPoolService(db=self.db),
            language_model_service=self,
        )
        return wrapper.invoke_with_fallback(tier, messages, **kwargs)

    def stream_with_model_pool_fallback(self, tier: str, messages: Any, **kwargs):
        """通过模型池 + FallbackLLMWrapper 执行带故障转移的流式 LLM 调用。"""
        from internal.service.fallback_llm_wrapper import FallbackLLMWrapper
        from internal.service.runtime_model_pool_service import RuntimeModelPoolService

        wrapper = FallbackLLMWrapper(
            runtime_model_pool_service=RuntimeModelPoolService(db=self.db),
            language_model_service=self,
        )
        return wrapper.stream_with_fallback(tier, messages, **kwargs)

    def _wrap_runtime_fallback_model(
        self,
        llm: BaseLanguageModel,
        model_config: dict[str, Any],
        tier: str | None = None,
    ) -> BaseLanguageModel:
        """为非默认文本模型添加运行时兜底代理。

        开启 runtime fallback 后，代理在单模型/Key 重连 ``retry_attempts`` 次失败时，
        会按 ``candidate_loader`` 从模型池挑选「同档位、同类型（chat）」候选模型
        逐一替换，候选全部失败后才回退默认兜底模型。
        """
        requested_model_ref = _normalize_model_ref(model_config)
        if requested_model_ref == _normalize_model_ref(self.get_default_model_config()):
            return llm

        candidate_loader = self._build_pool_candidate_loader(
            model_config=model_config,
            tier=tier,
        )

        # 如果已经是 RuntimeFallbackLanguageModelProxy（_instantiate_language_model 已包装），
        # 只更新运行时兜底相关字段，避免再次 from_model 导致 _build_soft_timeout_model
        # 克隆内层 proxy 时产生 _primary_model 损坏的副本（双重包装 Bug）
        if isinstance(llm, RuntimeFallbackLanguageModelProxy):
            object.__setattr__(llm, "_fallback_loader", self.load_default_language_model)
            object.__setattr__(llm, "_requested_model_config", deepcopy(model_config or {}))
            object.__setattr__(llm, "_requested_model_ref", _normalize_model_ref(model_config))
            object.__setattr__(llm, "_runtime_fallback_enabled", True)
            object.__setattr__(llm, "_retry_attempts", _runtime_retry_attempts())
            if candidate_loader is not None:
                object.__setattr__(llm, "_candidate_loader", candidate_loader)
                object.__setattr__(llm, "_candidate_models", [])
                object.__setattr__(llm, "_candidate_cursor", 0)
            return llm

        return RuntimeFallbackLanguageModelProxy.from_model(
            llm,
            fallback_loader=self.load_default_language_model,
            requested_model_config=model_config,
            runtime_fallback_enabled=True,
            features_source=list(getattr(llm, "features", []) or []),
            metadata_source=dict(getattr(llm, "metadata", {}) or {}),
            candidate_loader=candidate_loader,
            retry_attempts=_runtime_retry_attempts(),
        )

    def _build_pool_candidate_loader(
        self,
        model_config: dict[str, Any],
        tier: str | None = None,
    ) -> Callable[[], list[Any]] | None:
        """构造「同档位、同类型」候选模型的懒加载器（供代理故障转移轮换）。

        复用的基础设施：
        - RuntimeModelPoolService.select_model_with_fallback / get_active_models：
          同档位同类型、按 priority+成本排序挑选候选；
        - 候选实例经本方法（_wrap_runtime_fallback_model）递归包装，保证候选自身
          也具备「重连→再换同档候选→默认兜底」的完整故障转移能力。

        返回的 loader 每次调用实时从模型池解析（读取最新状态），返回可调用的 LLM
        实例列表（已排除当前正在使用的 provider+model）。模型池不可用时返回 None
        （代理退化为「单跳默认模型」的原行为）。
        """
        if not self._runtime_fallback_candidate_enabled():
            return None
        try:
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            pool_service = RuntimeModelPoolService(db=self.db, language_model_manager=self.language_model_manager)
        except Exception:
            logger.warning("构造模型池候选加载器失败，退化为默认模型兜底", exc_info=True)
            return None

        requested_ref = _normalize_model_ref(model_config)
        # 解析当前模型在模型池中的真实档位（保证「同档」精确匹配）；
        # 查不到时回退到显式 tier 或默认兜底档位
        effective_tier = tier
        model_type = "chat"
        if not effective_tier:
            effective_tier = self._lookup_pool_tier(requested_ref, pool_service)
        if not effective_tier:
            effective_tier = "2"

        def _loader() -> list[Any]:
            try:
                primary, candidates = pool_service.select_model_with_fallback(effective_tier, model_type)
            except Exception:
                logger.warning("模型池候选解析失败，跳过同档轮换 tier=%s", effective_tier, exc_info=True)
                return []
            chain = []
            if primary is not None:
                chain.append(primary)
            chain.extend(candidates or [])

            # 同 provider 优先：故障转移时先换「同一提供商」的其他型号（尽量贴近
            # 原 provider 的上下文缓存命名空间，同模型前缀可继续命中自动缓存）；
            # 同 provider 全部失败后才轮到跨 provider 候选。
            current_provider = requested_ref["provider"]
            current_model = requested_ref["model"]

            def _same_provider(m: Any) -> bool:
                return str(getattr(m, "provider", "")) == current_provider

            # Python sort 稳定：仅以「是否同 provider」为键分组，组内保留
            # select_model_with_fallback 原有的 priority+成本 相对顺序。
            chain.sort(key=lambda m: 0 if _same_provider(m) else 1)

            loaded: list[Any] = []
            for pool_model in chain:
                if str(getattr(pool_model, "provider", "")) == current_provider and str(
                    getattr(pool_model, "model_name", "")
                ) == current_model:
                    # 跳过当前正在使用的模型本身
                    continue
                try:
                    candidate_llm = self._resolve_pool_model_as_llm(pool_model)
                except Exception:
                    logger.warning(
                        "实例化同档候选模型失败 provider=%s model=%s",
                        getattr(pool_model, "provider", ""),
                        getattr(pool_model, "model_name", ""),
                        exc_info=True,
                    )
                    continue
                if candidate_llm is not None:
                    loaded.append(candidate_llm)
                if len(loaded) >= 3:
                    break
            return loaded

        return _loader

    def _lookup_pool_tier(self, requested_ref: dict[str, str], pool_service: Any) -> str | None:
        """按 provider+model 反查当前模型在模型池中的档位（同档匹配精度）。"""
        try:
            from internal.model.model_pool_entity import ModelPoolConfig

            pool_model = (
                self.db.session.query(ModelPoolConfig)
                .filter(
                    ModelPoolConfig.provider == requested_ref["provider"],
                    ModelPoolConfig.model_name == requested_ref["model"],
                    ModelPoolConfig.status == "active",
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
        """把模型池实体（ModelPoolConfig）实例化为 LLM，并递归套运行时兜底代理。

        复用 _try_resolve_pool_llm 的实例化路径（provider/key/base_url 解析），
        使候选与主模型具备一致的运行参数与故障转移能力。
        """
        from internal.model.model_pool_entity import ModelPoolConfig

        if not isinstance(pool_model, ModelPoolConfig):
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
            return self._wrap_runtime_fallback_model(llm, model_config)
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
        from internal.model.model_pool_entity import ModelKeyConfig, ModelPoolConfig
        from internal.model.model_provider_entity import ModelProviderConfig
        from internal.service.admin_model_pool_service import decrypt_key_value, normalize_provider_base_url

        model = self.db.session.query(ModelPoolConfig).filter(
            ModelPoolConfig.status == "active",
            ModelPoolConfig.model_type == "chat",
        ).order_by(
            ModelPoolConfig.priority.desc(),
            ModelPoolConfig.created_at.asc(),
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
        # 注意：ModelPoolConfig 是 SQLAlchemy 模型，其 .metadata 是表元数据(MetaData)而非 dict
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
