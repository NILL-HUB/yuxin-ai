import json
import logging
import math
import os
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken

from internal.exception import (
    ConflictException,
    FailException,
    NotFoundException,
    ValidateErrorException,
)
from internal.extension.database_extension import db
from internal.lib.helper import escape_like_pattern
from internal.model.resource_pool_entity import (
    ModelKeyConfig,
    ResourcePoolConfig,
    ModelTierPolicy,
)
from internal.service.tool_credential_encryptor import mask_value
from pkg.paginator.paginator import clamp_pagination


logger = logging.getLogger(__name__)

# 无上下文概念的模型类型：不展示也不校验 token 上限，后端自动置 0
CONTEXT_LESS_MODEL_TYPES = frozenset(
    {"image_generation", "video_generation", "tts", "asr", "ocr", "visual_embedding", "api_tool"}
)

# OpenAI 兼容 Chat 类接口的路径后缀，完整地址模式下需要剥离，避免 langchain 重复追加
_OPENAI_COMPAT_PATH_SUFFIXES = (
    "/chat/completions",
    "/completions",
    "/embeddings",
    "/images/generations",
    "/audio/transcriptions",
    "/audio/speech",
    "/rerank",
)


def normalize_provider_base_url(base_url: str, is_full_url: bool = False) -> str:
    """将供应商 base_url 规范化为 langchain 可用的形式。

    - is_full_url=False（默认）：base_url 已填到 /v1 级，原样返回（langchain 会自行追加路径）。
    - is_full_url=True：base_url 为完整 endpoint（含 /chat/completions 等），
      剥离尾部路径后缀，让 langchain 自行追加，避免出现重复路径。
    """
    if not base_url:
        return base_url
    if not is_full_url:
        return base_url
    normalized = base_url.rstrip("/")
    for suffix in _OPENAI_COMPAT_PATH_SUFFIXES:
        if normalized.lower().endswith(suffix):
            return normalized[: -len(suffix)].rstrip("/")
    return normalized


def _load_fernet() -> Fernet:
    """加载 Fernet 密钥（复用 MODEL_KEY_ENCRYPTION_KEY）。

    未配置或为占位符时：生产环境直接抛错阻止启动，开发环境生成临时内存密钥并 WARNING。
    """
    from internal.service.tool_credential_encryptor import load_fernet_from_env

    return load_fernet_from_env("MODEL_KEY_ENCRYPTION_KEY", "模型池凭证")


_FERNET = _load_fernet()


def encrypt_key_value(value: str) -> str:
    if not value:
        return ""
    return _FERNET.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_key_value(token: str) -> str:
    if not token:
        return ""
    try:
        return _FERNET.decrypt(token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


class AdminModelPoolService:
    def __init__(self, session=None):
        self.session = session or db.session

    @staticmethod
    def _timestamp(value) -> int | None:
        if value is None:
            return None
        return int(value.replace(tzinfo=UTC).timestamp())

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def _quantity_tiers(raw) -> dict:
        """校验并归一「按量分档」配置，返回 ``{"quantity_tiers": [...]}``。

        ## 为什么（2026-12-02 用户反馈）

        很多按量资源的官方定价是**分档**的（如 Seedream-5.5 按单张像素
        0.13/0.23/0.52 元/张）。此前系统只有单一 ``price_per_call``，
        只能取某一档——低档亏本或高档多收。

        ## 结构校验（宁拒勿错）

        每条必须是 ``{"max": 正数, "price": 非负, "cost": 非负(可省), "label": str(可省)}``；
        任何一条非法则**整批拒绝**（返回空 dict），避免半套档位导致算错钱。
        档位按 ``max`` 升序归一存储。
        """
        if not raw:
            return {}
        if not isinstance(raw, (list, tuple)):
            return {}
        parsed = []
        for item in raw:
            if not isinstance(item, dict):
                return {}
            try:
                upper = float(item.get("max"))
            except (TypeError, ValueError):
                return {}
            if upper <= 0:
                return {}
            try:
                price = float(item.get("price", 0) or 0)
                cost = float(item.get("cost", price) or price)
            except (TypeError, ValueError):
                return {}
            if price < 0 or cost < 0:
                return {}
            label = str(item.get("label") or f"≤{upper:g}")[:32]
            parsed.append({"max": upper, "price": price, "cost": cost, "label": label})
        parsed.sort(key=lambda x: x["max"])
        return {"quantity_tiers": parsed}

    @staticmethod
    def _decimal(value, default: str = "0.000000") -> Decimal:
        """把入参转 Decimal（None / 非法值回落到 default）。

        注意：本方法必须是 ``@staticmethod``——作为普通方法时第一个位置参数会被
        实参占用，``default`` 取到 ``None`` 且 ``Decimal(None)`` 直接抛
        ``TypeError``（创建模型时表现为「conversion from NoneType to Decimal」）。
        """
        try:
            return Decimal(str(value if value is not None else default))
        except Exception:
            return Decimal(str(default or "0.000000"))

    @staticmethod
    def _bool(value) -> bool:
        return str(value or "").lower() in ("true", "1", "yes", "on")

    @staticmethod
    def _require_fields(payload: dict, required: dict[str, str]) -> None:
        """写入接口的字段级非空校验（缺参返回 400，而不是 KeyError→500）。

        统一收敛在 service：路由只负责取 JSON，不各自再写一套必填校验，
        直接调用 service（后台脚本/单测）也能得到相同的 400 契约。
        """
        errors = {
            name: [f"{label}不能为空"]
            for name, label in required.items()
            if not isinstance(payload.get(name), str) or not payload.get(name).strip()
        }
        if errors:
            raise ValidateErrorException("请求参数不完整", data=errors)

    @staticmethod
    def _peak_windows(value):
        if isinstance(value, (list, dict)):
            return value
        text = str(value or "")
        if not text.strip():
            return []
        try:
            data = json.loads(text)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _validate_peak_windows(self, windows: list, *, peak_valley_enabled: bool) -> None:
        """峰谷开启时校验窗口合法性；有错误抛 FailException 拒绝保存。

        仅校验非空列表里的元素：非法 JSON 解析得到 []、或开了峰谷但暂未配窗口
        均不报错（引擎此时无窗口命中，全部按常规价计费）。
        """
        if not peak_valley_enabled or not windows:
            return
        from internal.core.billing.pricing_guard import validate_peak_windows

        errors = validate_peak_windows(windows)
        if errors:
            raise FailException(message="；".join(errors))

    def _billing_config(self, code: str, default: str) -> Decimal:
        """读取全局计费配置（billing_config.code -> value_numeric），异常回落默认值。"""
        try:
            from internal.model.billing import BillingConfig
            row = self.session.query(BillingConfig).filter(BillingConfig.code == code).one_or_none()
            if row is not None and row.value_numeric:
                return Decimal(str(row.value_numeric))
        except Exception:
            pass
        return Decimal(default)

    def _config_min_margin_ratio(self) -> Decimal:
        return self._billing_config("min_margin_ratio", "0.1")

    def _config_cap_ratio(self) -> Decimal:
        return self._billing_config("official_price_cap_ratio", "1.1")

    @staticmethod
    def _pricing_mode(payload: dict) -> str:
        """解析计价形态：只认 pricing_mode 字段，非法值按按 token 处理。"""
        raw = str(payload.get("pricing_mode") or "").strip().lower()
        return "per_call" if raw == "per_call" else "token"

    def _validate_pricing_payload(
        self,
        payload: dict,
        *,
        pricing_mode: str,
        peak_valley_enabled: bool,
        cache_pricing_enabled: bool,
    ) -> None:
        """双界校验（不亏损 / 不高于官方），任一错误抛出 FailException 拒绝保存。"""
        from internal.core.billing.pricing_guard import (
            validate_per_call_bounds,
            validate_pricing_bounds,
        )

        if pricing_mode == "per_call":
            errors = validate_per_call_bounds(
                payload,
                min_margin_ratio=self._config_min_margin_ratio(),
                peak_valley_enabled=peak_valley_enabled,
            )
            call_prices = (
                "price_per_call",
                "peak_price_per_call",
                "valley_price_per_call",
            )
            if not any(self._decimal(payload.get(key)) > 0 for key in call_prices):
                errors.append("单次计价至少需要配置一个售价（常规/峰档/谷档）")
            if errors:
                raise FailException(message="；".join(errors))
            return

        errors = validate_pricing_bounds(
            payload,
            min_margin_ratio=self._config_min_margin_ratio(),
            peak_valley_enabled=peak_valley_enabled,
            cache_pricing_enabled=cache_pricing_enabled,
            official=None,
            official_price_cap_ratio=self._config_cap_ratio(),
        )
        # 按次计价双界（token 校验不覆盖此维度）：售价 ≥ 成本 × (1 + min_margin_ratio)
        price_call = self._decimal(payload.get("price_per_call"))
        cost_call = self._decimal(payload.get("cost_per_call"))
        if price_call > 0 and cost_call > 0:
            floor = cost_call * (Decimal("1") + self._config_min_margin_ratio())
            if price_call < floor:
                errors.append(
                    f"按次售价 {price_call} 元/次 低于成本 {cost_call}×{Decimal('1') + self._config_min_margin_ratio()}，将亏损"
                )
        if errors:
            raise FailException(message="；".join(errors))

    @staticmethod
    def _parse_datetime(value) -> datetime | None:
        if value is None or value == "":
            return None
        if isinstance(value, datetime):
            return value.replace(tzinfo=None) if value.tzinfo else value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return datetime.fromtimestamp(int(value), tz=UTC).replace(tzinfo=None)
            except (OverflowError, OSError, ValueError):
                return None
        if isinstance(value, str):
            text = value.strip()
            if text.isdigit():
                try:
                    return datetime.fromtimestamp(int(text), tz=UTC).replace(tzinfo=None)
                except (OverflowError, OSError, ValueError):
                    return None
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
            except ValueError:
                return None
        return None

    def list_models(self, *, search: str = "", provider: str = "", tier: str = "", status: str = "",
                    model_type: str = "", exclude_model_type: str = "",
                    current_page: int = 1, page_size: int = 20) -> dict:
        current_page, page_size = clamp_pagination(current_page, page_size)
        query = self.session.query(ResourcePoolConfig)
        search = (search or "").strip()
        if search:
            like_value = f"%{escape_like_pattern(search)}%"
            query = query.filter(
                (ResourcePoolConfig.model_name.ilike(like_value))
                | (ResourcePoolConfig.display_name.ilike(like_value))
            )
        if provider:
            query = query.filter(ResourcePoolConfig.provider == provider)
        if tier:
            query = query.filter(ResourcePoolConfig.tier == tier)
        if status:
            query = query.filter(ResourcePoolConfig.status == status)
        if model_type:
            query = query.filter(ResourcePoolConfig.model_type == model_type)
        if exclude_model_type:
            query = query.filter(ResourcePoolConfig.model_type != exclude_model_type)
        total = query.count()
        models = query.order_by(ResourcePoolConfig.created_at.desc()).offset((current_page - 1) * page_size).limit(page_size).all()
        return {
            "list": [self._serialize_model(model) for model in models],
            "paginator": {
                "total_record": total,
                "total_page": math.ceil(total / page_size) if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def get_model(self, model_id: UUID) -> dict:
        return self._serialize_model(self._get_model_or_raise(model_id))

    def create_model(self, payload: dict) -> dict:
        self._require_fields(payload, {"provider": "供应商", "model_name": "模型名称"})
        # 校验 provider 存在且 active
        provider_name = payload["provider"]
        from internal.model.model_provider_entity import ModelProviderConfig
        provider = self.session.query(ModelProviderConfig).filter_by(
            name=provider_name, status="active"
        ).first()
        if not provider:
            raise NotFoundException(f"供应商 {provider_name} 不存在或已禁用")

        # 校验同 provider 下 model_name 唯一
        existing = self.session.query(ResourcePoolConfig).filter_by(
            provider=provider_name, model_name=payload["model_name"]
        ).first()
        if existing:
            raise ConflictException(f"模型 {payload['model_name']} 在供应商 {provider_name} 下已存在")

        model_type = payload.get("model_type") or "chat"
        # embedding / 视觉编码模型自动探测维度（忽略前端传入的 embedding_dimension）
        embedding_dimension = 0
        if model_type in {"embedding", "visual_embedding"}:
            embedding_dimension = self._auto_probe_dimension(
                provider_name, payload["model_name"]
            )
        # 无上下文概念的模型类型（图片/视频生成、TTS/ASR/OCR），token 上限强制 0
        if model_type in CONTEXT_LESS_MODEL_TYPES:
            max_input_tokens = 0
            max_output_tokens = 0
        else:
            max_input_tokens = int(payload.get("max_input_tokens") or 0)
            max_output_tokens = int(payload.get("max_output_tokens") or 4096)

        model = ResourcePoolConfig(
            provider=payload["provider"],
            model_name=payload["model_name"],
            display_name=payload.get("display_name") or "",
            description=payload.get("description") or "",
            tier=payload.get("tier") or "2",
            capabilities=payload.get("capabilities") or [],
            price_per_1k_tokens=self._decimal(payload.get("price_per_1k_tokens")),
            input_price_per_1k_tokens=self._decimal(payload.get("input_price_per_1k_tokens")),
            output_price_per_1k_tokens=self._decimal(payload.get("output_price_per_1k_tokens")),
            input_cost_per_1k_tokens=self._decimal(payload.get("input_cost_per_1k_tokens")),
            output_cost_per_1k_tokens=self._decimal(payload.get("output_cost_per_1k_tokens")),
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
            status=payload.get("status") or "active",
            model_type=model_type,
            compatible_api=payload.get("compatible_api") or "openai",
            peak_valley_enabled=self._bool(payload.get("peak_valley_enabled")),
            cache_pricing_enabled=self._bool(payload.get("cache_pricing_enabled")),
            peak_windows=self._peak_windows(payload.get("peak_windows")),
            resource_config=self._quantity_tiers(payload.get("quantity_tiers")),
            input_cached_price_per_1k_tokens=self._decimal(payload.get("input_cached_price_per_1k_tokens")),
            input_cached_cost_per_1k_tokens=self._decimal(payload.get("input_cached_cost_per_1k_tokens")),
            peak_input_price_per_1k_tokens=self._decimal(payload.get("peak_input_price_per_1k_tokens")),
            peak_output_price_per_1k_tokens=self._decimal(payload.get("peak_output_price_per_1k_tokens")),
            peak_input_cached_price_per_1k_tokens=self._decimal(payload.get("peak_input_cached_price_per_1k_tokens")),
            peak_input_cost_per_1k_tokens=self._decimal(payload.get("peak_input_cost_per_1k_tokens")),
            peak_output_cost_per_1k_tokens=self._decimal(payload.get("peak_output_cost_per_1k_tokens")),
            peak_input_cached_cost_per_1k_tokens=self._decimal(payload.get("peak_input_cached_cost_per_1k_tokens")),
            valley_input_price_per_1k_tokens=self._decimal(payload.get("valley_input_price_per_1k_tokens")),
            valley_output_price_per_1k_tokens=self._decimal(payload.get("valley_output_price_per_1k_tokens")),
            valley_input_cached_price_per_1k_tokens=self._decimal(payload.get("valley_input_cached_price_per_1k_tokens")),
            valley_input_cost_per_1k_tokens=self._decimal(payload.get("valley_input_cost_per_1k_tokens")),
            valley_output_cost_per_1k_tokens=self._decimal(payload.get("valley_output_cost_per_1k_tokens")),
            valley_input_cached_cost_per_1k_tokens=self._decimal(payload.get("valley_input_cached_cost_per_1k_tokens")),
            price_per_call=self._decimal(payload.get("price_per_call")),
            cost_per_call=self._decimal(payload.get("cost_per_call")),
            pricing_mode=self._pricing_mode(payload),
            billing_unit=str(payload.get("billing_unit") or self._default_billing_unit(model_type))[:32],
            peak_price_per_call=self._decimal(payload.get("peak_price_per_call")),
            peak_cost_per_call=self._decimal(payload.get("peak_cost_per_call")),
            valley_price_per_call=self._decimal(payload.get("valley_price_per_call")),
            valley_cost_per_call=self._decimal(payload.get("valley_cost_per_call")),
            fallback_model_id=payload.get("fallback_model_id") or None,
            priority=int(payload.get("priority") or 0),
            embedding_dimension=embedding_dimension,
        )
        self._validate_peak_windows(
            model.peak_windows,
            peak_valley_enabled=bool(model.peak_valley_enabled),
        )
        self._validate_pricing_payload(
            payload,
            pricing_mode=self._pricing_mode(payload),
            peak_valley_enabled=self._bool(payload.get("peak_valley_enabled")),
            cache_pricing_enabled=self._bool(payload.get("cache_pricing_enabled")),
        )
        self.session.add(model)
        self.session.commit()

        self._invalidate_model_cache(model.provider, model.model_name)
        # embedding 模型维度变更时失效 EmbeddingsService 和 EmbeddingTableRouter 缓存
        self._invalidate_embedding_caches()
        return self._serialize_model(model)

    @staticmethod
    def _default_billing_unit(model_type: str) -> str:
        """按模型类型推断默认计量单位（与实际计价口径一致）。

        视频生成**按秒**计价（Seedance 3.02 元/秒），不是「元/条」——此前默认
        `video` 会让不填单位的模型显示「元/条」而实际按秒扣，单位与口径不符。
        前端 `ModelsView.DEFAULT_BILLING_UNIT_BY_TYPE` 与此处保持同源。
        """
        return {
            "image_generation": "image",
            "video_generation": "second",
            "tts": "second",
            "asr": "second",
            "ocr": "image",
            "digital_human": "second",
        }.get(str(model_type or ""), "call")

    def update_model(self, model_id: UUID, payload: dict) -> dict:
        model = self._get_model_or_raise(model_id)
        # 仅校验本次显式提交的必填字段，避免把「未提交」误判为空值
        self._require_fields(
            payload,
            {
                name: label
                for name, label in (("provider", "供应商"), ("model_name", "模型名称"))
                if name in payload
            },
        )
        # 记录变更前的关键字段，用于判断是否需要重新探测维度
        old_provider = model.provider
        old_model_name = model.model_name
        old_model_type = model.model_type

        if "provider" in payload:
            model.provider = payload["provider"]
        if "model_name" in payload:
            model.model_name = payload["model_name"]
        if "display_name" in payload:
            model.display_name = payload["display_name"] or ""
        if "description" in payload:
            model.description = payload["description"] or ""
        if "tier" in payload:
            model.tier = payload["tier"]
        if "capabilities" in payload:
            model.capabilities = payload["capabilities"] or []
        if "price_per_1k_tokens" in payload:
            model.price_per_1k_tokens = self._decimal(payload.get("price_per_1k_tokens"))
        if "input_price_per_1k_tokens" in payload:
            model.input_price_per_1k_tokens = self._decimal(payload.get("input_price_per_1k_tokens"))
        if "output_price_per_1k_tokens" in payload:
            model.output_price_per_1k_tokens = self._decimal(payload.get("output_price_per_1k_tokens"))
        if "input_cost_per_1k_tokens" in payload:
            model.input_cost_per_1k_tokens = self._decimal(payload.get("input_cost_per_1k_tokens"))
        if "output_cost_per_1k_tokens" in payload:
            model.output_cost_per_1k_tokens = self._decimal(payload.get("output_cost_per_1k_tokens"))
        if "quantity_tiers" in payload:
            # 与既有 resource_config 合并（不覆盖其他键，如 api_tool 的 schema/header）
            tiers = self._quantity_tiers(payload.get("quantity_tiers"))
            merged = dict(model.resource_config or {})
            if tiers:
                merged.update(tiers)
            else:
                merged.pop("quantity_tiers", None)
            model.resource_config = merged
        if "peak_valley_enabled" in payload:
            model.peak_valley_enabled = self._bool(payload.get("peak_valley_enabled"))
        if "cache_pricing_enabled" in payload:
            model.cache_pricing_enabled = self._bool(payload.get("cache_pricing_enabled"))
        if "peak_windows" in payload:
            model.peak_windows = self._peak_windows(payload.get("peak_windows"))
        if "input_cached_price_per_1k_tokens" in payload:
            model.input_cached_price_per_1k_tokens = self._decimal(payload.get("input_cached_price_per_1k_tokens"))
        if "input_cached_cost_per_1k_tokens" in payload:
            model.input_cached_cost_per_1k_tokens = self._decimal(payload.get("input_cached_cost_per_1k_tokens"))
        if "peak_input_price_per_1k_tokens" in payload:
            model.peak_input_price_per_1k_tokens = self._decimal(payload.get("peak_input_price_per_1k_tokens"))
        if "peak_output_price_per_1k_tokens" in payload:
            model.peak_output_price_per_1k_tokens = self._decimal(payload.get("peak_output_price_per_1k_tokens"))
        if "peak_input_cached_price_per_1k_tokens" in payload:
            model.peak_input_cached_price_per_1k_tokens = self._decimal(payload.get("peak_input_cached_price_per_1k_tokens"))
        if "peak_input_cost_per_1k_tokens" in payload:
            model.peak_input_cost_per_1k_tokens = self._decimal(payload.get("peak_input_cost_per_1k_tokens"))
        if "peak_output_cost_per_1k_tokens" in payload:
            model.peak_output_cost_per_1k_tokens = self._decimal(payload.get("peak_output_cost_per_1k_tokens"))
        if "peak_input_cached_cost_per_1k_tokens" in payload:
            model.peak_input_cached_cost_per_1k_tokens = self._decimal(payload.get("peak_input_cached_cost_per_1k_tokens"))
        if "valley_input_price_per_1k_tokens" in payload:
            model.valley_input_price_per_1k_tokens = self._decimal(payload.get("valley_input_price_per_1k_tokens"))
        if "valley_output_price_per_1k_tokens" in payload:
            model.valley_output_price_per_1k_tokens = self._decimal(payload.get("valley_output_price_per_1k_tokens"))
        if "valley_input_cached_price_per_1k_tokens" in payload:
            model.valley_input_cached_price_per_1k_tokens = self._decimal(payload.get("valley_input_cached_price_per_1k_tokens"))
        if "valley_input_cost_per_1k_tokens" in payload:
            model.valley_input_cost_per_1k_tokens = self._decimal(payload.get("valley_input_cost_per_1k_tokens"))
        if "valley_output_cost_per_1k_tokens" in payload:
            model.valley_output_cost_per_1k_tokens = self._decimal(payload.get("valley_output_cost_per_1k_tokens"))
        if "valley_input_cached_cost_per_1k_tokens" in payload:
            model.valley_input_cached_cost_per_1k_tokens = self._decimal(payload.get("valley_input_cached_cost_per_1k_tokens"))
        if "price_per_call" in payload:
            model.price_per_call = self._decimal(payload.get("price_per_call"))
        if "cost_per_call" in payload:
            model.cost_per_call = self._decimal(payload.get("cost_per_call"))
        if "pricing_mode" in payload:
            model.pricing_mode = self._pricing_mode(payload)
        if "billing_unit" in payload:
            model.billing_unit = str(payload.get("billing_unit") or "call").strip()[:32] or "call"
        if "peak_price_per_call" in payload:
            model.peak_price_per_call = self._decimal(payload.get("peak_price_per_call"))
        if "peak_cost_per_call" in payload:
            model.peak_cost_per_call = self._decimal(payload.get("peak_cost_per_call"))
        if "valley_price_per_call" in payload:
            model.valley_price_per_call = self._decimal(payload.get("valley_price_per_call"))
        if "valley_cost_per_call" in payload:
            model.valley_cost_per_call = self._decimal(payload.get("valley_cost_per_call"))
        if "max_input_tokens" in payload:
            model.max_input_tokens = int(payload.get("max_input_tokens") or 0)
        if "max_output_tokens" in payload:
            model.max_output_tokens = int(payload.get("max_output_tokens") or 0)
        if "status" in payload:
            model.status = payload["status"]
        if "fallback_model_id" in payload:
            model.fallback_model_id = payload["fallback_model_id"] or None
        if "priority" in payload:
            model.priority = int(payload.get("priority") or 0)
        if "model_type" in payload:
            model.model_type = payload["model_type"]
        if "compatible_api" in payload:
            model.compatible_api = payload["compatible_api"]
        # 忽略前端传入的 embedding_dimension，由系统自动探测

        # 无上下文概念的模型类型（图片/视频生成、TTS/ASR/OCR），token 上限强制 0
        if model.model_type in CONTEXT_LESS_MODEL_TYPES:
            model.max_input_tokens = 0
            model.max_output_tokens = 0

        # 判断是否需要重新探测维度：
        # 1. model_type 变为嵌入类（embedding / visual_embedding），且之前不是同一类型
        # 2. model_type 仍为同一嵌入类，但 provider 或 model_name 变更
        new_model_type = model.model_type
        need_probe = False
        if new_model_type in {"embedding", "visual_embedding"}:
            if old_model_type != new_model_type:
                need_probe = True
            elif old_provider != model.provider or old_model_name != model.model_name:
                need_probe = True
        else:
            # 非嵌入类模型，维度清零
            model.embedding_dimension = 0

        if need_probe:
            model.embedding_dimension = self._auto_probe_dimension(
                model.provider, model.model_name
            )

        model.updated_at = self._now()
        self._validate_peak_windows(
            model.peak_windows,
            peak_valley_enabled=bool(model.peak_valley_enabled),
        )
        self._validate_pricing_payload(
            payload,
            pricing_mode=(
                self._pricing_mode(payload)
                if "pricing_mode" in payload
                else (getattr(model, "pricing_mode", "token") or "token")
            ),
            peak_valley_enabled=(
                self._bool(payload.get("peak_valley_enabled"))
                if "peak_valley_enabled" in payload
                else bool(model.peak_valley_enabled)
            ),
            cache_pricing_enabled=(
                self._bool(payload.get("cache_pricing_enabled"))
                if "cache_pricing_enabled" in payload
                else bool(model.cache_pricing_enabled)
            ),
        )
        self.session.commit()
        # 模型定义（能力/价格/类型等）变更后必须失效 LanguageModelManager 缓存，
        # 否则运行时仍按旧的 ModelFeature 判定（曾导致修正 capabilities 后 60s 内不生效）。
        self._invalidate_model_cache(model.provider, model.model_name)
        # embedding 模型维度变更时失效 EmbeddingsService 和 EmbeddingTableRouter 缓存
        self._invalidate_embedding_caches()
        return self._serialize_model(model)

    def delete_model(self, model_id: UUID) -> None:
        model = self._get_model_or_raise(model_id)
        # 前置校验：无 model_id 精确关联的 Key
        precise_keys_count = (
            self.session.query(ModelKeyConfig)
            .filter(ModelKeyConfig.model_id == str(model.id))
            .count()
        )
        if precise_keys_count > 0:
            raise ConflictException(
                f"存在 {precise_keys_count} 个 model_id 精确关联的 Key，请先删除或解绑"
            )
        provider_name = model.provider
        model_name = model.model_name
        # 记录是否为 embedding 模型，删除后需失效维度缓存
        is_embedding = model.model_type == "embedding"
        self.session.delete(model)
        self.session.commit()

        self._invalidate_model_cache(provider_name, model_name)
        if is_embedding:
            self._invalidate_embedding_caches()

    def set_model_status(self, model_id: UUID, status: str) -> dict:
        model = self._get_model_or_raise(model_id)
        model.status = status
        model.updated_at = self._now()
        self.session.commit()
        self._invalidate_model_cache(model.provider, model.model_name)
        if model.model_type == "embedding":
            self._invalidate_embedding_caches()
        return self._serialize_model(model)

    def list_keys(self, *, provider: str = "", status: str = "", resource_kind: str = "",
                  exclude_resource_kind: str = "", current_page: int = 1, page_size: int = 20) -> dict:
        current_page, page_size = clamp_pagination(current_page, page_size)
        query = self.session.query(ModelKeyConfig)
        if provider:
            query = query.filter(ModelKeyConfig.provider == provider)
        if status:
            query = query.filter(ModelKeyConfig.status == status)
        if resource_kind:
            query = query.filter(ModelKeyConfig.resource_kind == resource_kind)
        if exclude_resource_kind:
            query = query.filter(ModelKeyConfig.resource_kind != exclude_resource_kind)
        total = query.count()
        keys = query.order_by(ModelKeyConfig.created_at.desc()).offset((current_page - 1) * page_size).limit(page_size).all()
        return {
            "list": [self._serialize_key(key) for key in keys],
            "paginator": {
                "total_record": total,
                "total_page": math.ceil(total / page_size) if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def _create_api_tool_key(self, payload: dict) -> dict:
        """创建/覆盖 API 工具凭证（多字段存 KEY 池，复用额度/熔断/轮换）。"""
        from internal.model.resource_pool_entity import ResourcePoolConfig

        provider_name = str(payload.get("provider") or "").strip()
        resource = (
            self.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.provider == provider_name,
                ResourcePoolConfig.model_type == "api_tool",
            )
            .one_or_none()
        )
        if resource is None:
            raise NotFoundException("API 工具资源不存在，请先在 API 工具管理中创建工具")
        submitted = payload.get("credentials")
        fields: dict[str, str] = {}
        if isinstance(submitted, list):
            for item in submitted:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                value = str(item.get("value") or "").strip()
                if name and value:
                    fields[name] = value
        else:
            key_value = str(payload.get("key_value") or "").strip()
            if key_value:
                field_name = str(payload.get("credential_field") or "Authorization").strip() or "Authorization"
                fields[field_name] = key_value
        if not fields:
            raise ValidateErrorException("至少填写一个凭证字段")

        key = (
            self.session.query(ModelKeyConfig)
            .filter(
                ModelKeyConfig.model_id == str(resource.id),
                ModelKeyConfig.resource_kind == "api_tool",
            )
            .order_by(ModelKeyConfig.created_at.asc())
            .first()
        )
        from internal.service.admin_model_pool_service import decrypt_key_value

        if key is None:
            key = ModelKeyConfig(
                provider=provider_name,
                key_alias=str(payload.get("key_alias") or resource.model_name or "API 工具凭证"),
                key_value_encrypted="",
                resource_kind="api_tool",
                credential_schema=[],
                credentials_encrypted={},
                tenant_quota=self._decimal(payload.get("tenant_quota"), "0.0000"),
                status=payload.get("status") or "active",
                model_id=str(resource.id),
                effective_at=self._parse_datetime(payload.get("effective_at")),
                expires_at=self._parse_datetime(payload.get("expires_at")),
                used_credits=self._decimal(payload.get("used_credits"), "0.0000"),
            )
            self.session.add(key)
        else:
            if payload.get("key_alias"):
                key.key_alias = str(payload["key_alias"])
            if payload.get("tenant_quota") is not None:
                key.tenant_quota = self._decimal(payload.get("tenant_quota"), "0.0000")
            if payload.get("status"):
                key.status = payload["status"]
            key.effective_at = self._parse_datetime(payload.get("effective_at")) or key.effective_at
            key.expires_at = self._parse_datetime(payload.get("expires_at")) or key.expires_at

        merged: dict[str, str] = {}
        for name, encrypted in (key.credentials_encrypted or {}).items():
            try:
                merged[str(name)] = decrypt_key_value(str(encrypted))
            except Exception:
                continue
        merged.update(fields)
        key.credentials_encrypted = {name: encrypt_key_value(value) for name, value in merged.items()}
        key.credential_schema = [{"name": name, "secret": True} for name in merged]
        key.resource_kind = "api_tool"
        key.provider = provider_name
        self.session.commit()
        return self._serialize_key(key)

    def create_key(self, payload: dict) -> dict:
        # 必填字段分两档：
        # - 全路径必需：provider / key_alias（用于定位与展示）；
        # - 仅**模型 Key** 必需 `key_value`（单值）：API 工具凭证走多字段 `credentials`，
        #   没有 `key_value`。此前把 key_value 放进第一档，导致 API 工具凭证创建
        #   必 400（`_require_fields` 在 api_tool 分支之前就抛了，2026-11-30 核查发现）。
        #
        # 注意顺序：先报「provider / key_alias 都缺」这类基础错误（一次性列全），
        # 只有确定是模型 Key 时才继续要求 key_value，避免把 API 工具的合法请求判成缺字段。
        provider_name = str(payload.get("provider") or "").strip()
        base_required = {"provider": "供应商", "key_alias": "Key 别名"}
        if provider_name.startswith("api_tool:"):
            self._require_fields(payload, base_required)
            return self._create_api_tool_key(payload)

        self._require_fields(
            payload, {**base_required, "key_value": "Key 值"}
        )

        # 校验 provider 存在且 active
        from internal.model.model_provider_entity import ModelProviderConfig
        provider = self.session.query(ModelProviderConfig).filter_by(
            name=provider_name, status="active"
        ).first()
        if not provider:
            raise NotFoundException(f"供应商 {provider_name} 不存在或已禁用")

        # 若填了 model_id，校验模型存在且 provider 一致
        model = None
        if payload.get("model_id"):
            model = self.session.query(ResourcePoolConfig).filter_by(id=payload["model_id"]).first()
            if not model:
                raise NotFoundException("关联模型不存在")
            if model.provider != provider_name:
                raise ConflictException("模型的供应商与 Key 的供应商不一致")

        # 资源类型：KEY 行自带权威字段，创建时确定，列表不再反推
        if provider_name.startswith("api_tool:"):
            resource_kind = "api_tool"
        elif model is not None:
            resource_kind = str(model.model_type or "chat")
        else:
            same_provider_model = (
                self.session.query(ResourcePoolConfig)
                .filter_by(provider=provider_name)
                .first()
            )
            resource_kind = str(
                (same_provider_model.model_type if same_provider_model else "chat") or "chat"
            )

        key = ModelKeyConfig(
            provider=provider_name,
            key_alias=payload["key_alias"],
            key_value_encrypted=encrypt_key_value(payload.get("key_value") or ""),
            resource_kind=resource_kind,
            tenant_quota=self._decimal(payload.get("tenant_quota"), "0.0000"),
            status=payload.get("status") or "active",
            model_id=payload.get("model_id") or None,
            effective_at=self._parse_datetime(payload.get("effective_at")),
            expires_at=self._parse_datetime(payload.get("expires_at")),
            used_credits=self._decimal(payload.get("used_credits"), "0.0000"),
        )
        self.session.add(key)
        self.session.commit()
        return self._serialize_key(key)

    def update_key(self, key_id: UUID, payload: dict) -> dict:
        key = self._get_key_or_raise(key_id)
        if "provider" in payload:
            key.provider = payload["provider"]
        if "key_alias" in payload:
            key.key_alias = payload["key_alias"]
        if "key_value" in payload and payload["key_value"]:
            key.key_value_encrypted = encrypt_key_value(payload["key_value"])
        if "tenant_quota" in payload:
            key.tenant_quota = self._decimal(payload.get("tenant_quota"), "0.0000")
        if "status" in payload:
            key.status = payload["status"]
        if "model_id" in payload:
            key.model_id = payload["model_id"] or None
        if "effective_at" in payload:
            key.effective_at = self._parse_datetime(payload.get("effective_at"))
        if "expires_at" in payload:
            key.expires_at = self._parse_datetime(payload.get("expires_at"))
        if "used_credits" in payload:
            key.used_credits = self._decimal(payload.get("used_credits"), "0.0000")
        key.updated_at = self._now()
        self.session.commit()
        return self._serialize_key(key)

    def delete_key(self, key_id: UUID) -> None:
        key = self._get_key_or_raise(key_id)
        self.session.delete(key)
        self.session.commit()

    def set_key_status(self, key_id: UUID, status: str) -> dict:
        key = self._get_key_or_raise(key_id)
        key.status = status
        key.updated_at = self._now()
        self.session.commit()
        return self._serialize_key(key)

    def list_tier_policies(self) -> dict:
        # 不再自动 seed 硬编码档位，档位由用户通过 CRUD 自定义
        policies = self.session.query(ModelTierPolicy).order_by(
            ModelTierPolicy.sort_order.asc(),
            ModelTierPolicy.tier_code.asc(),
        ).all()
        # 首次访问且表为空时，seed 默认的 5 个数字档位
        if not policies:
            self._ensure_default_tier_policies()
            policies = self.session.query(ModelTierPolicy).order_by(
                ModelTierPolicy.sort_order.asc(),
                ModelTierPolicy.tier_code.asc(),
            ).all()
        return {"list": [self._serialize_tier_policy(policy) for policy in policies]}

    def _ensure_default_tier_policies(self) -> None:
        """首次查询表为空时 seed 5 个默认数字档位。"""
        default_tiers = [
            ("1", "经济型", 1),
            ("2", "标准型", 2),
            ("3", "强力型", 3),
            ("4", "视觉型", 4),
            ("5", "长上下文型", 5),
        ]
        now = self._now()
        for tier_code, tier_name, sort_order in default_tiers:
            existing = self.session.query(ModelTierPolicy).filter(ModelTierPolicy.tier_code == tier_code).one_or_none()
            if existing is None:
                self.session.add(ModelTierPolicy(
                    tier_code=tier_code,
                    tier_name=tier_name,
                    sort_order=sort_order,
                    allowed_models=[],
                    default_model="",
                    created_at=now,
                    updated_at=now,
                ))
        self.session.commit()

    def create_tier_policy(self, payload: dict) -> dict:
        tier_code = str(payload.get("tier_code") or "").strip()
        if not tier_code:
            raise ValidateErrorException("档位标识不能为空")
        existing = self.session.query(ModelTierPolicy).filter(ModelTierPolicy.tier_code == tier_code).one_or_none()
        if existing is not None:
            raise ConflictException(f"档位标识 {tier_code} 已存在")
        tier_name = str(payload.get("tier_name") or "").strip()
        if not tier_name:
            raise ValidateErrorException("档位名称不能为空")
        policy = ModelTierPolicy(
            tier_code=tier_code,
            tier_name=tier_name,
            sort_order=int(payload.get("sort_order") or 0),
            allowed_models=payload.get("allowed_models") or [],
            default_model=payload.get("default_model") or "",
            created_at=self._now(),
            updated_at=self._now(),
        )
        self.session.add(policy)
        self.session.commit()
        return self._serialize_tier_policy(policy)

    def update_tier_policy(self, tier_code: str, payload: dict) -> dict:
        policy = self.session.query(ModelTierPolicy).filter(ModelTierPolicy.tier_code == tier_code).one_or_none()
        if policy is None:
            raise NotFoundException("档位策略不存在")
        if "tier_name" in payload and payload["tier_name"]:
            policy.tier_name = str(payload["tier_name"]).strip()
        if "sort_order" in payload:
            policy.sort_order = int(payload.get("sort_order") or 0)
        if "allowed_models" in payload:
            policy.allowed_models = payload["allowed_models"] or []
        if "default_model" in payload:
            policy.default_model = payload["default_model"] or ""
        policy.updated_at = self._now()
        self.session.commit()
        return self._serialize_tier_policy(policy)

    def delete_tier_policy(self, tier_code: str) -> None:
        policy = self.session.query(ModelTierPolicy).filter(ModelTierPolicy.tier_code == tier_code).one_or_none()
        if policy is None:
            raise NotFoundException("档位策略不存在")
        # 前置校验：仍有模型引用该档位时不允许删除
        ref_count = self.session.query(ResourcePoolConfig).filter(ResourcePoolConfig.tier == tier_code).count()
        if ref_count > 0:
            raise ConflictException(f"仍有 {ref_count} 个模型引用该档位，请先迁移后再删除")
        self.session.delete(policy)
        self.session.commit()

    def _get_model_or_raise(self, model_id: UUID) -> ResourcePoolConfig:
        model = self.session.query(ResourcePoolConfig).filter(ResourcePoolConfig.id == model_id).one_or_none()
        if model is None:
            raise NotFoundException("模型配置不存在")
        return model

    def _invalidate_model_cache(self, provider_name: str, model_name: str) -> None:
        """失效 LanguageModelManager 中的 model 缓存。

        ⚠️ 必须用**应用级** injector（`app.http.module.injector`）：python-injector 的
        singleton 按 Injector 实例隔离，`Injector()` 会新建一棵容器树、拿到的是另一个
        manager 实例——清的是它自己的缓存，运行中的那棵树不受影响（历史实现即如此，
        导致「后台改完能力标签/模型配置，最多 60s 才生效」，还被误当成 TTL 的正常行为）。
        """
        try:
            from app.http.module import injector
            from internal.core.language_model.language_model_manager import LanguageModelManager

            manager = injector.get(LanguageModelManager)
            manager.invalidate_model(provider_name, model_name)
        except Exception:
            logger.warning(
                "模型缓存主动失效失败（将依赖 60s TTL 兜底）provider=%s model=%s",
                provider_name,
                model_name,
                exc_info=True,
            )

    @staticmethod
    def _invalidate_embedding_caches() -> None:
        """失效 EmbeddingsService 和 EmbeddingTableRouter 的维度缓存。

        在 embedding 模型创建/更新/删除/状态变更时调用，确保后续请求读取最新维度配置。
        """
        try:
            from internal.service.embedding_table_router import EmbeddingTableRouter
            router = EmbeddingTableRouter.get_instance()
            router.invalidate_dimension_cache()
        except Exception:
            pass
        try:
            from app.http.module import injector
            from internal.service.embeddings_service import EmbeddingsService
            svc = injector.get(EmbeddingsService)
            svc.invalidate_model_cache()
            # 重置系统默认 embeddings（触发下次访问时重新从 DB 加载）
            svc._embeddings = None
            svc._cache_backed_embeddings = None
            svc._dimension = None
            svc._provider = None
            svc._model = None
        except Exception:
            pass

    @staticmethod
    def _probe_embedding_dimension(
        provider: str,
        model_name: str,
        api_key: str,
        base_url: str | None = None,
    ) -> int:
        """探测 embedding 模型的实际输出维度。

        通过调用 embed_query 获取一个真实向量，返回其维度。
        如果原生维度 > 2000（pgvector 限制），自动尝试 MRL 降维。

        降维策略：部分供应商（如 SiliconFlow）只支持特定维度值（如 512/1024/1536/2048/4096），
        不支持任意值。因此按候选维度列表从大到小尝试，找到第一个 ≤2000 且成功的维度。

        Args:
            provider: 供应商名称
            model_name: 模型名称
            api_key: API Key
            base_url: API 基础 URL

        Returns:
            探测到的维度（1-2000），探测失败返回 0
        """
        from langchain_openai import OpenAIEmbeddings
        from internal.service.embedding_table_router import MAX_SUPPORTED_DIMENSION
        from internal.service.embeddings_service import _EMBEDDING_MODEL_DIMENSIONS

        probe_text = "维度探测测试"
        # MRL 降维候选维度（从大到小尝试，均为 ≤2000 的常用值，避免浪费 API 调用）
        mrl_candidates = [1536, 1024, 768, 512]

        try:
            # 1. 先不传 dimensions，探测原生维度
            embeddings = OpenAIEmbeddings(
                model=model_name,
                api_key=api_key,
                base_url=base_url or None,
            )
            vector = embeddings.embed_query(probe_text)
            native_dim = len(vector)
            logger.info(
                "_probe_embedding_dimension: %s/%s 原生维度 %d",
                provider, model_name, native_dim,
            )

            # 2. 原生维度 ≤ 2000，直接使用
            if native_dim <= MAX_SUPPORTED_DIMENSION:
                return native_dim

            # 3. 原生维度 > 2000，按候选维度列表尝试 MRL 降维
            logger.info(
                "_probe_embedding_dimension: %s/%s 原生维度 %d > %d，尝试 MRL 降维候选 %s",
                provider, model_name, native_dim, MAX_SUPPORTED_DIMENSION, mrl_candidates,
            )
            for candidate_dim in mrl_candidates:
                try:
                    embeddings_mrl = OpenAIEmbeddings(
                        model=model_name,
                        api_key=api_key,
                        base_url=base_url or None,
                        dimensions=candidate_dim,
                    )
                    vector_mrl = embeddings_mrl.embed_query(probe_text)
                    actual_dim = len(vector_mrl)
                    if actual_dim <= MAX_SUPPORTED_DIMENSION:
                        logger.info(
                            "_probe_embedding_dimension: %s/%s MRL 降维成功 %d -> %d",
                            provider, model_name, native_dim, actual_dim,
                        )
                        return actual_dim
                except Exception as e:
                    logger.info(
                        "_probe_embedding_dimension: %s/%s 候选维度 %d 不支持，尝试下一个: %s",
                        provider, model_name, candidate_dim, str(e)[:80],
                    )
                    continue

            # 4. 所有候选维度都失败，使用内置字典兜底
            logger.warning(
                "_probe_embedding_dimension: %s/%s 所有 MRL 候选维度都失败，使用内置字典兜底",
                provider, model_name,
            )
            fallback_dim = _EMBEDDING_MODEL_DIMENSIONS.get(provider, {}).get(model_name)
            if fallback_dim and fallback_dim <= MAX_SUPPORTED_DIMENSION:
                return fallback_dim
            return 0
        except Exception as e:
            logger.warning(
                "_probe_embedding_dimension: 探测失败 %s/%s，错误: %s",
                provider, model_name, str(e),
            )
            # 探测失败时使用内置字典兜底
            fallback_dim = _EMBEDDING_MODEL_DIMENSIONS.get(provider, {}).get(model_name)
            if fallback_dim:
                return min(fallback_dim, MAX_SUPPORTED_DIMENSION)
            return 0

    def _resolve_api_key_and_base_url(self, provider: str) -> tuple[str, str | None]:
        """解析供应商的 API Key 和 base_url（用于维度探测）。

        优先使用 provider 级别的 active key，找不到则返回空字符串。
        """
        from internal.model.model_provider_entity import ModelProviderConfig
        provider_config = self.session.query(ModelProviderConfig).filter_by(
            name=provider
        ).first()
        base_url = (
            normalize_provider_base_url(
                provider_config.default_base_url,
                is_full_url=bool(getattr(provider_config, "is_full_url", False)),
            ) if provider_config and provider_config.default_base_url else None
        )

        key = self.session.query(ModelKeyConfig).filter(
            ModelKeyConfig.provider == provider,
            ModelKeyConfig.status == "active",
        ).order_by(
            ModelKeyConfig.used_credits.asc(),
            ModelKeyConfig.created_at.asc(),
        ).first()
        if key is None:
            return "", base_url
        api_key = decrypt_key_value(key.key_value_encrypted)
        return api_key, base_url

    def _auto_probe_dimension(self, provider: str, model_name: str) -> int:
        """自动探测 embedding 模型维度。

        解析 provider 的 API Key，调用 _probe_embedding_dimension。
        探测失败时记录警告，返回 0（由内置字典兜底）。
        """
        api_key, base_url = self._resolve_api_key_and_base_url(provider)
        if not api_key:
            logger.warning(
                "_auto_probe_dimension: provider=%s 无可用 API Key，跳过维度探测",
                provider,
            )
            # 使用内置字典兜底
            from internal.service.embeddings_service import _EMBEDDING_MODEL_DIMENSIONS
            from internal.service.embedding_table_router import MAX_SUPPORTED_DIMENSION
            dim = _EMBEDDING_MODEL_DIMENSIONS.get(provider, {}).get(model_name)
            return min(dim, MAX_SUPPORTED_DIMENSION) if dim else 0
        return self._probe_embedding_dimension(
            provider=provider,
            model_name=model_name,
            api_key=api_key,
            base_url=base_url,
        )

    def _get_key_or_raise(self, key_id: UUID) -> ModelKeyConfig:
        key = self.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key_id).one_or_none()
        if key is None:
            raise NotFoundException("模型Key不存在")
        return key

    def _serialize_model(self, model: ResourcePoolConfig) -> dict:
        return {
            "id": str(model.id),
            "provider": model.provider,
            "model_name": model.model_name,
            "display_name": model.display_name or "",
            "description": model.description or "",
            "tier": model.tier,
            "capabilities": list(model.capabilities or []),
            "quantity_tiers": list((model.resource_config or {}).get("quantity_tiers") or []),
            "price_per_1k_tokens": f"{Decimal(str(model.price_per_1k_tokens or 0)):.6f}",
            "input_price_per_1k_tokens": f"{Decimal(str(model.input_price_per_1k_tokens or 0)):.6f}",
            "output_price_per_1k_tokens": f"{Decimal(str(model.output_price_per_1k_tokens or 0)):.6f}",
            "input_cost_per_1k_tokens": f"{Decimal(str(model.input_cost_per_1k_tokens or 0)):.6f}",
            "output_cost_per_1k_tokens": f"{Decimal(str(model.output_cost_per_1k_tokens or 0)):.6f}",
            "peak_valley_enabled": bool(model.peak_valley_enabled),
            "cache_pricing_enabled": bool(model.cache_pricing_enabled),
            "peak_windows": json.dumps(model.peak_windows or [], ensure_ascii=False),
            "input_cached_price_per_1k_tokens": f"{Decimal(str(model.input_cached_price_per_1k_tokens or 0)):.6f}",
            "input_cached_cost_per_1k_tokens": f"{Decimal(str(model.input_cached_cost_per_1k_tokens or 0)):.6f}",
            "peak_input_price_per_1k_tokens": f"{Decimal(str(model.peak_input_price_per_1k_tokens or 0)):.6f}",
            "peak_output_price_per_1k_tokens": f"{Decimal(str(model.peak_output_price_per_1k_tokens or 0)):.6f}",
            "peak_input_cached_price_per_1k_tokens": f"{Decimal(str(model.peak_input_cached_price_per_1k_tokens or 0)):.6f}",
            "peak_input_cost_per_1k_tokens": f"{Decimal(str(model.peak_input_cost_per_1k_tokens or 0)):.6f}",
            "peak_output_cost_per_1k_tokens": f"{Decimal(str(model.peak_output_cost_per_1k_tokens or 0)):.6f}",
            "peak_input_cached_cost_per_1k_tokens": f"{Decimal(str(model.peak_input_cached_cost_per_1k_tokens or 0)):.6f}",
            "valley_input_price_per_1k_tokens": f"{Decimal(str(model.valley_input_price_per_1k_tokens or 0)):.6f}",
            "valley_output_price_per_1k_tokens": f"{Decimal(str(model.valley_output_price_per_1k_tokens or 0)):.6f}",
            "valley_input_cached_price_per_1k_tokens": f"{Decimal(str(model.valley_input_cached_price_per_1k_tokens or 0)):.6f}",
            "valley_input_cost_per_1k_tokens": f"{Decimal(str(model.valley_input_cost_per_1k_tokens or 0)):.6f}",
            "valley_output_cost_per_1k_tokens": f"{Decimal(str(model.valley_output_cost_per_1k_tokens or 0)):.6f}",
            "valley_input_cached_cost_per_1k_tokens": f"{Decimal(str(model.valley_input_cached_cost_per_1k_tokens or 0)):.6f}",
            "price_per_call": f"{Decimal(str(model.price_per_call or 0)):.6f}",
            "cost_per_call": f"{Decimal(str(model.cost_per_call or 0)):.6f}",
            "pricing_mode": str(getattr(model, "pricing_mode", "token") or "token"),
            "billing_unit": str(getattr(model, "billing_unit", "call") or "call"),
            "peak_price_per_call": f"{Decimal(str(model.peak_price_per_call or 0)):.6f}",
            "peak_cost_per_call": f"{Decimal(str(model.peak_cost_per_call or 0)):.6f}",
            "valley_price_per_call": f"{Decimal(str(model.valley_price_per_call or 0)):.6f}",
            "valley_cost_per_call": f"{Decimal(str(model.valley_cost_per_call or 0)):.6f}",
            "max_input_tokens": int(model.max_input_tokens or 0),
            "max_output_tokens": int(model.max_output_tokens or 0),
            "status": model.status,
            "model_type": model.model_type,
            "compatible_api": model.compatible_api,
            "embedding_dimension": int(model.embedding_dimension or 0),
            "fallback_model_id": model.fallback_model_id or None,
            "priority": int(model.priority or 0),
            "created_at": self._timestamp(model.created_at),
            "updated_at": self._timestamp(model.updated_at),
        }

    def _serialize_key(self, key: ModelKeyConfig) -> dict:
        raw_value = decrypt_key_value(key.key_value_encrypted)
        return {
            "id": str(key.id),
            "provider": key.provider,
            "key_alias": key.key_alias,
            "resource_kind": str(getattr(key, "resource_kind", "") or "chat"),
            "has_credentials": bool(key.credentials_encrypted) or bool(key.key_value_encrypted),
            "credential_fields": [
                str(item.get("name"))
                for item in (key.credential_schema or [])
                if isinstance(item, dict) and item.get("name")
            ],
            "key_mask": mask_value(raw_value),
            "tenant_quota": f"{Decimal(str(key.tenant_quota or 0)):.4f}",
            "status": key.status,
            "failure_count": int(key.failure_count or 0),
            "used_credits": f"{Decimal(str(key.used_credits or 0)):.4f}",
            "model_id": key.model_id or None,
            "last_used_at": self._timestamp(key.last_used_at),
            "effective_at": self._timestamp(key.effective_at),
            "expires_at": self._timestamp(key.expires_at),
            "created_at": self._timestamp(key.created_at),
            "updated_at": self._timestamp(key.updated_at),
        }

    def _serialize_tier_policy(self, policy: ModelTierPolicy) -> dict:
        return {
            "id": str(policy.id),
            "tier_code": policy.tier_code,
            "tier_name": policy.tier_name or "",
            "sort_order": int(policy.sort_order or 0),
            "allowed_models": list(policy.allowed_models or []),
            "default_model": policy.default_model or "",
            "created_at": self._timestamp(policy.created_at),
            "updated_at": self._timestamp(policy.updated_at),
        }
