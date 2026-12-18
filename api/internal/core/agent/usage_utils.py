from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import tiktoken

from internal.core.agent.entities.queue_entity import QueueEvent

logger = logging.getLogger(__name__)


def _log_call_usage(usage: dict | None) -> None:
    """每次 LLM 调用记一条用量（评估「上下文重放」成本的最小可观测量）。

    为什么在归一化入口打：所有 agent（单/多 agent、深度思考、direct_answer）的每次
    模型调用都会经过 `extract_token_usage*`，这里一行日志即可还原「单次请求带了多少
    上下文、一次任务打了几轮」——此前只能看到整条消息的合并总量，无法判断放大来自
    历史重放还是工具往返。
    """
    if not usage:
        return
    logger.info(
        "LLM 用量：prompt=%s completion=%s cached=%s total=%s",
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
        usage.get("cached_tokens", 0),
        usage.get("total_tokens", 0),
    )


_ENCODING = tiktoken.get_encoding("cl100k_base")
_DATA_URL_PATTERN = re.compile(
    r"data:[^;]+;base64,[A-Za-z0-9+/=]+",
    re.IGNORECASE,
)


def _to_non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _to_non_negative_float(value: Any) -> float:
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _get_event_value(event: Any) -> str:
    return str(getattr(event, "value", event) or "")


def normalize_usage_text(value: Any) -> str:
    """归一化用于 token 估算的文本，避免把 base64 图片内容计入 token。"""
    text = str(value or "")
    if not text:
        return ""
    return _DATA_URL_PATTERN.sub("data:image/...;base64,[base64]", text)


@dataclass(slots=True)
class AgentUsageSummary:
    total_token_count: int = 0
    total_price: float = 0.0
    latency: float = 0.0


def summarize_agent_thoughts(
    agent_thoughts: Iterable[Any],
    *,
    wall_clock_seconds: float | None = None,
) -> AgentUsageSummary:
    """聚合消息级 token / price / latency。

    说明：
    - token 与 price 直接按已去重 thought 列表求和。
    - latency 对 deep_complete 做去重处理；该事件是深度阶段总耗时摘要，
      若与各 deep_step 一起累加会明显高估总耗时。
    - wall_clock_seconds 给定时以其为上界：并行工具调用（ThreadPoolExecutor）
      会让各工具 duration 之和远大于真实墙钟（4 个并行 45s 工具 → 步骤和 180s），
      而「本轮耗时」对用户语义就是墙钟，因此不取超过墙钟的值。
    """
    total_token_count = 0
    total_price = 0.0
    regular_latency = 0.0
    deep_phase_step_latency = 0.0
    deep_phase_complete_latency = 0.0
    max_latency = 0.0

    for agent_thought in agent_thoughts:
        total_token_count += _to_non_negative_int(getattr(agent_thought, "total_token_count", 0))
        total_price += _to_non_negative_float(getattr(agent_thought, "total_price", 0.0))

        latency = _to_non_negative_float(getattr(agent_thought, "latency", 0.0))
        max_latency = max(max_latency, latency)
        event = _get_event_value(getattr(agent_thought, "event", ""))
        if event == QueueEvent.DEEP_COMPLETE.value:
            deep_phase_complete_latency = max(deep_phase_complete_latency, latency)
        elif event in {
            QueueEvent.DEEP_THINKING.value,
            QueueEvent.DEEP_STEP.value,
            QueueEvent.DEEP_ARTIFACT_CREATED.value,
        }:
            deep_phase_step_latency += latency
        else:
            regular_latency += latency

    total_latency = regular_latency + (
        deep_phase_complete_latency or deep_phase_step_latency
    )

    effective_latency = total_latency or max_latency
    if wall_clock_seconds is not None and wall_clock_seconds > 0:
        effective_latency = (
            min(effective_latency, float(wall_clock_seconds))
            if effective_latency > 0
            else float(wall_clock_seconds)
        )
    return AgentUsageSummary(
        total_token_count=total_token_count,
        total_price=total_price,
        latency=effective_latency,
    )


@dataclass(slots=True)
class LanguageModelUsageTracker:
    """在不依赖 provider usage metadata 的情况下，估算 LLM 调用成本。"""

    input_price: float = 0.0
    output_price: float = 0.0
    price_unit: float = 0.0
    total_token_count: int = 0
    total_price: float = 0.0
    _patched_models: dict[int, dict[str, Any]] = field(default_factory=dict)

    def patch_model(self, model: Any) -> Any:
        if model is None:
            return model

        model_id = id(model)
        if model_id in self._patched_models:
            return model

        originals: dict[str, Any] = {}
        for method_name in ("invoke", "stream", "bind_tools", "with_structured_output", "bind"):
            original = getattr(model, method_name, None)
            if callable(original):
                originals[method_name] = original

        if not originals:
            return model

        self._patched_models[model_id] = {
            "model": model,
            "originals": originals,
        }

        if "invoke" in originals:
            original_invoke = originals["invoke"]

            def invoke_wrapper(*args, **kwargs):
                result = original_invoke(*args, **kwargs)
                self.record(args[0] if args else kwargs.get("input", ""), result)
                return result

            object.__setattr__(model, "invoke", invoke_wrapper)

        if "stream" in originals:
            original_stream = originals["stream"]

            def stream_wrapper(*args, **kwargs):
                gathered = None
                for chunk in original_stream(*args, **kwargs):
                    if gathered is None:
                        gathered = chunk
                    else:
                        try:
                            gathered += chunk
                        except Exception:
                            gathered = chunk
                    yield chunk

                if gathered is not None:
                    self.record(args[0] if args else kwargs.get("input", ""), gathered)

            object.__setattr__(model, "stream", stream_wrapper)

        for method_name in ("bind_tools", "with_structured_output", "bind"):
            if method_name not in originals:
                continue
            original_method = originals[method_name]

            def binder_wrapper(*args, __original=original_method, **kwargs):
                bound_model = __original(*args, **kwargs)
                return self.patch_model(bound_model)

            object.__setattr__(model, method_name, binder_wrapper)

        return model

    def restore(self) -> None:
        for payload in reversed(list(self._patched_models.values())):
            model = payload["model"]
            for method_name, original in payload["originals"].items():
                object.__setattr__(model, method_name, original)
        self._patched_models.clear()

    def record(self, model_input: Any, model_output: Any) -> None:
        input_token_count = len(_ENCODING.encode(normalize_usage_text(model_input)))
        output_token_count = len(_ENCODING.encode(normalize_usage_text(model_output)))
        self.total_token_count += input_token_count + output_token_count
        self.total_price += (
            input_token_count * self.input_price + output_token_count * self.output_price
        ) * self.price_unit


@contextmanager
def track_language_model_usage(model: Any):
    get_pricing = getattr(model, "get_pricing", None)
    pricing = get_pricing() if callable(get_pricing) else (0.0, 0.0, 0.0)
    tracker = LanguageModelUsageTracker(
        input_price=_to_non_negative_float(pricing[0] if len(pricing) > 0 else 0.0),
        output_price=_to_non_negative_float(pricing[1] if len(pricing) > 1 else 0.0),
        price_unit=_to_non_negative_float(pricing[2] if len(pricing) > 2 else 0.0),
    )
    tracker.patch_model(model)
    try:
        yield tracker
    finally:
        tracker.restore()


def _get_usage_field(container: Any, key: str, default: Any = None) -> Any:
    """从 dict / 对象中读取字段，兼容 provider 的两种返回形状。"""
    if container is None:
        return default
    if isinstance(container, dict):
        return container.get(key, default)
    return getattr(container, key, default)


def _extract_cached(usage) -> int:
    """从 usage（对象或 dict）中提取缓存命中 token 数，缺失返回 0。

    单一权威入口：所有 provider 的缓存字段都在这里归一，调用方禁止再写一套。

    解析顺序（取第一个非零候选，而不是第一个存在的字段——部分 provider 会同时
    给出多个形状，其中某个形状可能是缺省 0，按「存在」取值会读到假零值）：
    1. LangChain 标准：`input_token_details.cache_read`（OpenAI/Anthropic 流式共用）
    2. OpenAI 兼容：`prompt_tokens_details.cached_tokens`
    3. DeepSeek：`prompt_cache_hit_tokens`
    4. Anthropic 原生：`cache_read_input_tokens`
    """
    candidates = (
        _get_usage_field(_get_usage_field(usage, "input_token_details"), "cache_read"),
        _get_usage_field(_get_usage_field(usage, "prompt_tokens_details"), "cached_tokens"),
        _get_usage_field(usage, "prompt_cache_hit_tokens"),
        _get_usage_field(usage, "cache_read_input_tokens"),
    )
    for candidate in candidates:
        value = _to_non_negative_int(candidate)
        if value:
            return value
    return 0


def _build_usage_result(usage) -> dict | None:
    """把任意 provider 的 usage 形状归一为统一结果；无法识别返回 None。"""
    if not usage:
        return None

    _missing = object()
    prompt_raw = _get_usage_field(
        usage, "prompt_tokens", _get_usage_field(usage, "input_tokens", _missing)
    )
    completion_raw = _get_usage_field(
        usage, "completion_tokens", _get_usage_field(usage, "output_tokens", _missing)
    )
    total_raw = _get_usage_field(usage, "total_tokens", _missing)
    if prompt_raw is _missing and completion_raw is _missing and total_raw is _missing:
        # 非 usage 对象（例如普通 AIMessage 本身）不应被当成「全 0 用量」。
        return None

    prompt_tokens = _to_non_negative_int(prompt_raw)
    completion_tokens = _to_non_negative_int(completion_raw)
    total_tokens = _to_non_negative_int(total_raw)
    if not total_tokens:
        # Anthropic 只给 input/output，不给 total；不补全会让报表分母失真。
        total_tokens = prompt_tokens + completion_tokens

    result = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": _extract_cached(usage),
    }
    _log_call_usage(result)
    return result


def normalize_token_usage(usage) -> dict | None:
    """公开入口：把任意 provider 的 usage（dict 或对象）归一为统一结构。

    供「拿到的是 usage 本身」（原生 SDK 的 final chunk、Usage 对象）的调用方复用，
    避免各处再写一套字段解析。
    """
    return _build_usage_result(usage)


def extract_token_usage(response) -> dict | None:
    """从 LangChain LLM response 对象提取 token usage。

    支持多种格式：
    - response.response_metadata.token_usage（OpenAI 兼容）
    - response.response_metadata.usage（Anthropic 原生）
    - response.usage_metadata（LangChain v0.2+）
    - response 本身就是 Usage 对象（原生 SDK）

    Returns:
        {"prompt_tokens": int, "completion_tokens": int, "total_tokens": int, "cached_tokens": int}
        或 None（无法提取时）
    """
    # 1. 尝试 response_metadata 下的 token_usage / usage
    metadata = _get_usage_field(response, "response_metadata") or {}
    usage = (
        _get_usage_field(metadata, "token_usage")
        or _get_usage_field(metadata, "usage")
        or {}
    )
    result = _build_usage_result(usage)
    if result is not None:
        return result

    # 2. 尝试 usage_metadata（LangChain v0.2+ AIMessage）
    usage_meta = _get_usage_field(response, "usage_metadata") or {}
    result = _build_usage_result(usage_meta)
    if result is not None:
        return result

    # 3. 原生 SDK：response 本身带 prompt_tokens / input_tokens
    return _build_usage_result(response)


def extract_token_usage_from_stream(chunks: list) -> dict | None:
    """从 LangChain 流式调用的 chunk 列表中提取 token usage。

    流式调用中，最后一个 chunk 通常携带 usage_metadata。

    Args:
        chunks: llm.stream() 返回的所有 chunk 列表

    Returns:
        与 extract_token_usage 相同格式，或 None
    """
    if not chunks:
        return None

    # 检查最后一个 chunk
    last_chunk = chunks[-1]

    # 1. 检查 usage_metadata（LangChain 标准形状，缓存命中在 input_token_details）
    usage_meta = _get_usage_field(last_chunk, "usage_metadata") or {}
    result = _build_usage_result(usage_meta)
    if result is not None:
        return result

    # 2. 检查 response_metadata.token_usage
    metadata = _get_usage_field(last_chunk, "response_metadata") or {}
    usage = (
        _get_usage_field(metadata, "token_usage")
        or _get_usage_field(metadata, "usage")
        or {}
    )
    return _build_usage_result(usage)



def _resolve_feature_billing_attribution(
    account_id,
    message_id: str | None,
    activity_id: str | None,
    trigger_kind: str | None,
) -> tuple[Any, str, str]:
    """从显式参数 + `model_failover_context` 统一解析计费归因。

    - `trigger_kind` 未传时读上下文（默认 user_turn）；
    - `message_id` 优先，缺失时用任务/活动 id（主动式/定时任务/用户操作）；
    - `platform` 触发一律清空账号 —— 平台治理/基础设施永远不扣用户。
    """
    from internal.service.model_failover_context import (
        TRIGGER_PLATFORM,
        TRIGGER_USER_TURN,
        get_model_failover_context,
        normalize_trigger_kind,
    )

    ctx = get_model_failover_context()
    resolved_trigger = normalize_trigger_kind(
        trigger_kind if trigger_kind is not None else (ctx.trigger_kind if ctx else TRIGGER_USER_TURN)
    )
    resolved_message = message_id or (ctx.message_id if ctx else None)
    resolved_activity = activity_id or (ctx.activity_id if ctx else None)
    if account_id is None and ctx is not None:
        account_id = ctx.account_id
    if resolved_trigger == TRIGGER_PLATFORM:
        account_id = None
    attribution = str(resolved_message or resolved_activity or "").strip()
    return account_id, attribution, resolved_trigger


def _estimate_feature_pricing(model_id: str, input_tokens: int, output_tokens: int) -> tuple[int, int, str]:
    """尽量用定价引擎算出本次调用的预估售价/成本（失败返回 0，不阻塞记账）。"""
    if not model_id:
        return 0, 0, "provider_usage"
    try:
        from internal.core.billing.pricing_engine import PricingEngine

        plan = PricingEngine().plan_usage(
            str(model_id),
            input_tokens=max(int(input_tokens or 0), 0),
            output_tokens=max(int(output_tokens or 0), 0),
        )
        return (
            int(getattr(plan, "sell_credits", 0) or 0),
            int(getattr(plan, "cost_credits", 0) or 0),
            str(getattr(plan, "billing_basis", "") or "provider_usage"),
        )
    except Exception:  # noqa: BLE001 - 定价失败不影响扣费/记账
        return 0, 0, "provider_usage"


def charge_for_feature(
    credit_service,
    account_id,
    feature_key: str,
    token_count: int,
    *,
    model_id: str = "",
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    message_id: str | None = None,
    activity_id: str | None = None,
    trigger_kind: str | None = None,
) -> bool:
    """公共 AI 功能 LLM 调用后的统一记账入口（用户扣费 + 平台成本事件）。

    规则：
    - 用户触发（user_turn / user_action / user_delegated）且公共 AI 配置
      `billable=true` 且存在账号：扣用户算力并写用量事件（归因到 message/activity id）；
    - 平台触发（platform）、未配置账号或 `billable=false`：不扣用户，但写一条
      `account_id=NULL` 的平台成本用量事件（成本仍可见，避免平台成本缺失）；
    - 归因字段缺失时自动从 `model_failover_context` 补齐（会话内显式计费调用点
      无需各自透传 message_id）。
    """
    if int(token_count or 0) <= 0:
        return False

    account_id, attribution_id, resolved_trigger = _resolve_feature_billing_attribution(
        account_id, message_id, activity_id, trigger_kind
    )

    from internal.service.model_failover_context import TRIGGER_PLATFORM

    billable = False
    if resolved_trigger != TRIGGER_PLATFORM:
        try:
            from internal.service.resource_billing_service import (
                feature_billable as _feature_billable,
            )

            billable = bool(_feature_billable(feature_key))
        except Exception:  # noqa: BLE001 - 开关读取失败按不计费处理（保守，不误扣）
            logging.getLogger(__name__).warning(
                "读取 billable 开关失败，按不计费处理 feature=%s", feature_key, exc_info=True
            )

    message_uuid = None
    if attribution_id:
        from uuid import UUID as _UUID

        try:
            message_uuid = _UUID(attribution_id)
        except (ValueError, AttributeError, TypeError):
            message_uuid = None

    in_tok = int(input_tokens if input_tokens is not None else token_count or 0)
    out_tok = int(output_tokens if output_tokens is not None else 0)

    try:
        from internal.service.credit_service import CreditService

        should_charge_user = bool(
            resolved_trigger != TRIGGER_PLATFORM
            and billable
            and account_id is not None
            and isinstance(credit_service, CreditService)
        )
        if should_charge_user:
            result = credit_service.consume_for_feature(
                account_id,
                feature_key,
                token_count=token_count,
                model_id=model_id or None,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                message_id=message_uuid,
            )
            _record_feature_usage_event(
                credit_service=credit_service,
                account_id=account_id,
                feature_key=feature_key,
                model_id=model_id,
                token_count=token_count,
                input_tokens=in_tok,
                output_tokens=out_tok,
                result=result,
                attribution_id=attribution_id,
            )
            return True

        # 未扣用户（平台触发 / billable=false / 无账号）：写平台成本事件，保证成本可见
        _record_feature_usage_event(
            credit_service=credit_service,
            account_id=None,
            feature_key=feature_key,
            model_id=model_id,
            token_count=token_count,
            input_tokens=in_tok,
            output_tokens=out_tok,
            result=None,
            attribution_id=attribution_id,
            platform_borne=True,
        )
        return False
    except Exception:
        logging.getLogger(__name__).warning(
            "charge_for_feature failed: feature=%s, tokens=%d",
            feature_key,
            token_count,
            exc_info=True,
        )
        return False


def _record_feature_usage_event(
    *,
    credit_service,
    account_id,
    feature_key: str,
    model_id: str,
    token_count: int,
    input_tokens: int | None,
    output_tokens: int | None,
    result: dict | None,
    attribution_id: str | None = None,
    platform_borne: bool = False,
) -> None:
    """把一次 feature 调用写成 `billing_usage_event`（best-effort）。

    - 用户承担：`account_id` 为用户，`actual_credits` 取扣费返回值，
      `task_id=message_id/activity_id`（供按消息/会话统计聚合）；
    - 平台承担：`account_id=NULL`，`actual_credits=0`，尽量填充
      `estimated_credits / cost_credits`（按模型池定价）；只记成本、不扣用户。
    """
    try:
        from internal.model.billing import BillingUsageEvent

        session = getattr(credit_service, "session", None)
        if session is None:
            try:
                from internal.extension.database_extension import db

                session = db.session
            except Exception:
                return
        actual = 0
        if isinstance(result, dict):
            # 实扣额优先取 actual_compute_units；幂等命中返回旧流水的 amount（负数）
            # 时按绝对值回填，避免事件 actual_credits=0（显示 < 扣费）。
            actual = int(result.get("actual_compute_units") or 0)
            if actual == 0:
                raw_amount = (
                    result.get("amount")
                    or result.get("compute_units")
                    or result.get("credits")
                    or 0
                )
                actual = abs(int(raw_amount or 0))
        in_tok = int(input_tokens if input_tokens is not None else token_count or 0)
        out_tok = int(output_tokens if output_tokens is not None else 0)
        estimated, cost_credits, basis = _estimate_feature_pricing(
            model_id, in_tok, out_tok
        )
        is_platform = bool(platform_borne)
        if is_platform:
            actual = 0
        session.add(
            BillingUsageEvent(
                task_id=str(attribution_id or "")[:128],
                model_id=str(model_id or "")[:64] or None,
                source_type=str(feature_key)[:64],
                input_tokens=max(in_tok, 0),
                output_tokens=max(out_tok, 0),
                billing_basis=basis or "provider_usage",
                is_estimated=bool(is_platform and (estimated > 0 or cost_credits > 0)),
                estimated_credits=max(int(estimated or 0), 0),
                actual_credits=abs(actual),
                cost_credits=max(int(cost_credits or 0), 0),
                account_id=None if is_platform else account_id,
                resource_kind=str(feature_key)[:32],
                tool_name="",
            )
        )
        session.commit()
    except Exception:  # noqa: BLE001 - 账单事件失败不阻断扣费
        logger.warning(
            "feature 用量事件写入失败 feature=%s", feature_key, exc_info=True
        )


# ---------------------------------------------------------------------------
# LCEL 链式调用 token 用量捕获
# ---------------------------------------------------------------------------

# 优先使用 langchain_community 的 get_openai_callback；若未安装则降级为
# 基于 langchain_core BaseCallbackHandler 的自定义 handler。
try:
    from langchain_community.callbacks import get_openai_callback  # type: ignore
except ImportError:  # pragma: no cover - 环境差异
    get_openai_callback = None  # type: ignore


from langchain_core.callbacks import BaseCallbackHandler


class _UsageTrackingHandler(BaseCallbackHandler):
    """get_openai_callback 不可用时的降级方案：通过回调捕获 token usage。

    使用方式：将实例传入 chain.invoke/stream 的 config={"callbacks": [handler]}，
    调用结束后通过 handler.total_tokens 读取总 token 数。
    """

    def __init__(self) -> None:
        self.total_tokens: int = 0

    def on_llm_end(self, response, **_kwargs) -> None:
        llm_output = getattr(response, "llm_output", None) or {}
        token_usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
        if token_usage:
            self.total_tokens += int(token_usage.get("total_tokens", 0) or 0)
