# api/internal/core/language_model/language_model_manager.py
"""语言模型管理器 — 动态懒加载缓存版本

替代原静态 yaml 加载，改为从数据库懒加载 Provider/Model 配置，
TTL 60s 兜底 + CRUD 主动失效缓存 + RLock 线程安全。
"""

import logging
import threading
import time
from typing import Any

from injector import inject, singleton
from pydantic import BaseModel, PrivateAttr

from internal.exception import NotFoundException
from internal.model.model_provider_entity import ModelProviderConfig
from internal.model.model_pool_entity import ModelPoolConfig
from .entities.model_entity import ModelEntity, ModelFeature
from .entities.provider_entity import ProviderEntity


# capabilities 标签归一化映射：将人类可读标签映射到 ModelFeature 枚举值
# 说明：管理员在后台可用中文/英文混合标注能力，此处同时收录两种语言的常见写法，
# 避免"配了能力却被静默丢弃"（历史缺陷：中文标签不识别，导致 bind_tools 闸门误判）。
_CAPABILITY_LABEL_TO_FEATURE: dict[str, ModelFeature] = {
    # tool_call 别名（英文）
    "tool_call": ModelFeature.TOOL_CALL,
    "tool_calling": ModelFeature.TOOL_CALL,
    "tool": ModelFeature.TOOL_CALL,
    "tools": ModelFeature.TOOL_CALL,
    "function_calling": ModelFeature.TOOL_CALL,
    "function_call": ModelFeature.TOOL_CALL,
    "tools_call": ModelFeature.TOOL_CALL,
    # tool_call 别名（中文）
    "工具调用": ModelFeature.TOOL_CALL,
    "函数调用": ModelFeature.TOOL_CALL,
    "调用工具": ModelFeature.TOOL_CALL,
    "工具能力": ModelFeature.TOOL_CALL,
    "工具": ModelFeature.TOOL_CALL,
    # agent_thought 别名（英文）
    "agent_thought": ModelFeature.AGENT_THOUGHT,
    "agent": ModelFeature.AGENT_THOUGHT,
    "thought": ModelFeature.AGENT_THOUGHT,
    "reasoning": ModelFeature.AGENT_THOUGHT,
    "reasoning_model": ModelFeature.AGENT_THOUGHT,
    # agent_thought 别名（中文）
    "深度推理": ModelFeature.AGENT_THOUGHT,
    "深度思考": ModelFeature.AGENT_THOUGHT,
    "智能体推理": ModelFeature.AGENT_THOUGHT,
    "强推理": ModelFeature.AGENT_THOUGHT,
    "推理": ModelFeature.AGENT_THOUGHT,
    # image_input 别名（英文）
    "image_input": ModelFeature.IMAGE_INPUT,
    "vision": ModelFeature.IMAGE_INPUT,
    "multimodal": ModelFeature.IMAGE_INPUT,
    # image_input 别名（中文）
    "图片输入": ModelFeature.IMAGE_INPUT,
    "多模态": ModelFeature.IMAGE_INPUT,
    "多模态理解": ModelFeature.IMAGE_INPUT,
    "多模态视觉": ModelFeature.IMAGE_INPUT,
    "多模态理解和识别": ModelFeature.IMAGE_INPUT,
    "视觉": ModelFeature.IMAGE_INPUT,
    "图像识别": ModelFeature.IMAGE_INPUT,
}

# 中文复合标签兜底：管理员常写"XX工具调用能力""多模态理解和识别"这类复合词，
# 精确匹配命中不到，按高精度子串做定向兜底（仅在精确匹配失败后使用）。
_CAPABILITY_SUBSTRING_HINTS: tuple[tuple[str, ModelFeature], ...] = (
    ("工具调用", ModelFeature.TOOL_CALL),
    ("函数调用", ModelFeature.TOOL_CALL),
    ("深度推理", ModelFeature.AGENT_THOUGHT),
    ("多模态", ModelFeature.IMAGE_INPUT),
    ("图片输入", ModelFeature.IMAGE_INPUT),
)


# 能力域规范词表：**「擅长什么」的统一词汇**（供「按能力挑模型 / 按能力挑 Agent」使用）。
# 为什么需要：能力标签是运营在后台手填的自由文本（实测「编程能力超强」「Vibe Coding」
# 「深度推理模型」「1M上下文」混着写），而需求侧可能写中文或英文；没有共享规范词，
# 能力匹配就只能相等匹配、必然挑不到模型。两侧都先过 canonical_capability 再比较。
_CAPABILITY_DOMAIN_ALIASES: dict[str, str] = {
    # 编程 / 代码 / 工程
    "编程": "coding", "编程能力超强": "coding", "代码": "coding", "写代码": "coding",
    "软件开发": "coding", "软件工程": "coding", "coding": "coding", "code": "coding",
    "vibe coding": "coding", "vibecoding": "coding",
    # 推理 / 思考（**必须整族写在这里**：只写「推理模型」会让「推理」「深度推理」落到
    # feature 别名路径归成 agent_thought，同义的两个写法得到两个规范词 → 匹配数算错）
    "推理": "reasoning", "推理模型": "reasoning", "深度推理": "reasoning",
    "深度思考": "reasoning", "强推理": "reasoning", "推理能力": "reasoning", "思考": "reasoning",
    # 长上下文 / 长文档
    "长上下文": "long_context", "1m上下文": "long_context", "1m": "long_context",
    "128k": "long_context", "长文本": "long_context", "长文档": "long_context",
    "longcontext": "long_context",
    # 写作 / 文案 / 创意
    "写作": "writing", "文案": "writing", "文本创作": "writing", "文案能力": "writing",
    # 翻译 / 多语言
    "翻译": "translation", "多语言": "multilingual", "multilingual": "multilingual",
    # 结构化输出
    "json输出": "json_output", "结构化输出": "json_output", "json_output": "json_output",
    # 生成类模态（按能力挑模态模型时用）
    "文生视频": "text_to_video", "图生视频": "image_to_video", "视频生成": "video_generation",
    "文生图": "text_to_image", "图片生成": "image_generation", "绘图": "image_generation",
    "语音合成": "tts", "语音识别": "asr", "嵌入模型": "embedding", "重排序模型": "rerank",
    "图像编辑": "image_edit", "抠图": "image_edit",
}

# 子串扫描顺序：长键优先（避免「推理」抢在「深度推理」前面命中）
_DOMAIN_KEYS_BY_LENGTH: tuple[tuple[str, str], ...] = tuple(
    sorted(_CAPABILITY_DOMAIN_ALIASES.items(), key=lambda item: -len(item[0]))
)


def _normalize_capability_to_feature(raw: str) -> ModelFeature | None:
    """将 capabilities 字符串归一化为 ModelFeature 枚举值，无法识别时返回 None。"""
    if not isinstance(raw, str):
        return None
    normalized = raw.strip().lower().replace(" ", "_").replace("-", "_")
    # 1. 直接匹配 ModelFeature 枚举值
    try:
        return ModelFeature(normalized)
    except ValueError:
        pass
    # 2. 匹配别名映射（含中英文）
    mapped = _CAPABILITY_LABEL_TO_FEATURE.get(normalized)
    if mapped is not None:
        return mapped
    # 3. 中文复合标签兜底（高精度子串）
    for token, feature in _CAPABILITY_SUBSTRING_HINTS:
        if token in raw:
            return feature
    return None


def canonical_capability(raw: str) -> str:
    """能力标签 → **规范词**（中英互通、自由文本可识别）；识别不了返回归一化原串。

    单一权威：能力词汇表就在本模块（与 `_CAPABILITY_LABEL_TO_FEATURE` 同源），
    模型路由、Agent 匹配、指挥官提示词共用一份，禁止各写一套别名表。

    归一顺序：精确域别名 → 既有 feature 别名（复用 26 条中英写法）→ 域别名子串
    （长键优先）→ 既有中文复合词兜底 → 原串。
    """
    if not isinstance(raw, str):
        return ""
    text = raw.strip().lower()
    for ch in (" ", "_", "-", "　"):
        text = text.replace(ch, "")
    if not text:
        return ""
    direct = _CAPABILITY_DOMAIN_ALIASES.get(text)
    if direct:
        return direct
    feature_alias_key = raw.strip().lower().replace(" ", "_").replace("-", "_")
    feature = _CAPABILITY_LABEL_TO_FEATURE.get(feature_alias_key)
    if feature is not None:
        return feature.value
    for token, canonical in _DOMAIN_KEYS_BY_LENGTH:
        if len(token) >= 2 and token in text:
            return canonical
    for token, feature in _CAPABILITY_SUBSTRING_HINTS:
        if token in raw:
            return feature.value
    return text


from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


@inject
@singleton
class LanguageModelManager(BaseModel):
    """语言模型管理器 — 数据库驱动的懒加载缓存"""

    # 使用 PrivateAttr 声明私有属性（pydantic v2 要求）
    _db: Any = PrivateAttr(default=None)
    _provider_cache: dict = PrivateAttr(default_factory=dict)
    _model_cache: dict = PrivateAttr(default_factory=dict)
    _lock: Any = PrivateAttr(default=None)

    CACHE_TTL_SECONDS: int = 60

    model_config = {"arbitrary_types_allowed": True}

    def __init__(self, db: SQLAlchemy = None, **data):
        super().__init__(**data)
        self._db = db
        self._provider_cache: dict[str, tuple[ProviderEntity, float]] = {}
        self._model_cache: dict[str, dict[str, tuple[ModelEntity, float]]] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Provider 懒加载
    # ------------------------------------------------------------------

    def get_or_load_provider(self, provider_name: str) -> ProviderEntity:
        """懒加载供应商实体，命中缓存直接返回

        Args:
            provider_name: 供应商唯一标识

        Returns:
            ProviderEntity 实例

        Raises:
            NotFoundException: 供应商不存在或已禁用
        """
        with self._lock:
            cached = self._provider_cache.get(provider_name)
            if cached and (time.time() - cached[1]) < self.CACHE_TTL_SECONDS:
                return cached[0]

            if self._db is None:
                raise NotFoundException(f"数据库未初始化，无法加载供应商: {provider_name}")

            provider_config = (
                self._db.session.query(ModelProviderConfig)
                .filter_by(name=provider_name, status="active")
                .first()
            )
            if not provider_config:
                raise NotFoundException(f"供应商 {provider_name} 不存在或已禁用")

            entity = self._build_provider_entity(provider_config)
            self._provider_cache[provider_name] = (entity, time.time())
            self._model_cache.setdefault(provider_name, {})
            return entity

    def get_providers(self) -> list[ProviderEntity]:
        """获取所有 active 供应商列表（用于前端下拉）"""
        if self._db is None:
            return []
        configs = (
            self._db.session.query(ModelProviderConfig)
            .filter_by(status="active")
            .order_by(ModelProviderConfig.created_at.asc())
            .all()
        )
        return [self._build_provider_entity(c) for c in configs]

    # ------------------------------------------------------------------
    # Model 懒加载
    # ------------------------------------------------------------------

    def get_or_load_model_entity(self, provider_name: str, model_name: str) -> ModelEntity:
        """懒加载模型实体

        Args:
            provider_name: 供应商唯一标识
            model_name: 模型名称

        Returns:
            ModelEntity 实例

        Raises:
            NotFoundException: 模型不存在或已禁用
        """
        # 确保 provider 已加载
        provider_entity = self.get_or_load_provider(provider_name)

        with self._lock:
            cache = self._model_cache.get(provider_name, {})
            cached = cache.get(model_name)
            if cached and (time.time() - cached[1]) < self.CACHE_TTL_SECONDS:
                return cached[0]

            if self._db is None:
                raise NotFoundException(f"数据库未初始化，无法加载模型: {model_name}")

            model_config = (
                self._db.session.query(ModelPoolConfig)
                .filter_by(provider=provider_name, model_name=model_name, status="active")
                .first()
            )
            if not model_config:
                raise NotFoundException(f"模型 {model_name} 不存在或已禁用")

            entity = self._build_model_entity(model_config, provider_entity)
            self._model_cache.setdefault(provider_name, {})[model_name] = (entity, time.time())
            return entity

    # ------------------------------------------------------------------
    # 缓存失效
    # ------------------------------------------------------------------

    def invalidate_provider(self, provider_name: str) -> None:
        """失效整个供应商缓存（含其下所有模型）"""
        with self._lock:
            self._provider_cache.pop(provider_name, None)
            self._model_cache.pop(provider_name, None)
        logger.info("Provider 缓存失效: name=%s", provider_name)

    def invalidate_model(self, provider_name: str, model_name: str) -> None:
        """失效单个模型缓存"""
        with self._lock:
            if provider_name in self._model_cache:
                self._model_cache[provider_name].pop(model_name, None)
        logger.info("Model 缓存失效: provider=%s, model=%s", provider_name, model_name)

    def invalidate_all(self) -> None:
        """全量失效缓存（启动/调试用）"""
        with self._lock:
            self._provider_cache.clear()
            self._model_cache.clear()
        logger.info("所有模型缓存已清空")

    # ------------------------------------------------------------------
    # 实体构建（从 DB 记录 → pydantic 实体）
    # ------------------------------------------------------------------

    def _build_provider_entity(self, config: ModelProviderConfig) -> ProviderEntity:
        """从 DB 记录构建 ProviderEntity"""
        from internal.service.admin_model_pool_service import normalize_provider_base_url

        return ProviderEntity(
            name=config.name,
            label=config.label or config.name,
            description=config.description or "",
            icon=config.icon or "",
            background=config.background or "#FFFFFF",
            default_base_url=normalize_provider_base_url(
                config.default_base_url,
                is_full_url=bool(getattr(config, "is_full_url", False)),
            ),
            supported_model_types=config.supported_model_types or ["chat"],
            extra_headers=dict(getattr(config, "extra_headers", None) or {}),
        )

    def _build_model_entity(
        self,
        model_config: ModelPoolConfig,
        provider_entity: ProviderEntity,
    ) -> ModelEntity:
        """从 DB 记录构建 ModelEntity（替代从 yaml 构建）"""
        # 将 capabilities 列表转换为 ModelFeature 枚举列表（支持人类可读标签归一化）
        raw_features = model_config.capabilities or []
        features: list[ModelFeature] = []
        for f in raw_features:
            feature = _normalize_capability_to_feature(f)
            if feature is not None and feature not in features:
                features.append(feature)

        # 上下文窗口与输出上限拆分：输入侧用 max_input_tokens，输出侧用 max_output_tokens
        # （兼容历史 max_tokens 总窗口字段）
        context_window = model_config.max_input_tokens or model_config.max_tokens or 4096
        max_output_tokens = model_config.max_output_tokens or 4096

        fallback_price = float(model_config.price_per_1k_tokens or 0)
        peak_valley_enabled = bool(getattr(model_config, "peak_valley_enabled", False))
        cache_pricing_enabled = bool(getattr(model_config, "cache_pricing_enabled", False))
        peak_windows = getattr(model_config, "peak_windows", None) or []

        def _flat_price(attr: str) -> float:
            """flat 售价：拆分价缺失/为 0 时回退 price_per_1k_tokens（保持旧语义）。"""
            value = float(getattr(model_config, attr, None) or 0)
            return value or fallback_price

        def _flat_cost(attr: str) -> float:
            return float(getattr(model_config, attr, None) or 0)

        def _tier_price(tier: str, attr: str) -> float:
            return float(getattr(model_config, f"{tier}_{attr}", None) or 0)

        def _tier_cost(tier: str, attr: str) -> float:
            return float(getattr(model_config, f"{tier}_{attr}", None) or 0)

        def _tier_pricing(tier: str) -> dict[str, float]:
            return {
                "input": _tier_price(tier, "input_price_per_1k_tokens"),
                "output": _tier_price(tier, "output_price_per_1k_tokens"),
                "input_cached": _tier_price(tier, "input_cached_price_per_1k_tokens"),
                "input_cost": _tier_cost(tier, "input_cost_per_1k_tokens"),
                "output_cost": _tier_cost(tier, "output_cost_per_1k_tokens"),
                "input_cached_cost": _tier_cost(tier, "input_cached_cost_per_1k_tokens"),
            }

        # 完整定价对象：保留 input/output/unit 键保持向后兼容
        # （AgentThought total_price 等仍消费 pricing.input/output），
        # 并新增 cached/成本/峰谷开关/峰谷窗口/峰谷各档售价与成本，供展示层消费。
        pricing = {
            "input": _flat_price("input_price_per_1k_tokens"),
            "output": _flat_price("output_price_per_1k_tokens"),
            "input_cached": _flat_price("input_cached_price_per_1k_tokens"),
            "input_cost": _flat_cost("input_cost_per_1k_tokens"),
            "output_cost": _flat_cost("output_cost_per_1k_tokens"),
            "input_cached_cost": _flat_cost("input_cached_cost_per_1k_tokens"),
            "peak_valley_enabled": peak_valley_enabled,
            "cache_pricing_enabled": cache_pricing_enabled,
            "peak_windows": peak_windows,
            "peak": _tier_pricing("peak"),
            "valley": _tier_pricing("valley"),
            "unit": 0.001,
        }

        return ModelEntity(
            model=model_config.model_name,
            label=model_config.display_name or model_config.model_name,
            model_type=model_config.model_type,
            features=features,
            context_window=context_window,
            max_output_tokens=max_output_tokens,
            attributes={
                "model": model_config.model_name,
                "openai_api_base": provider_entity.default_base_url,
                "openai_api_key": "",  # 由 attribute_overrides 运行时注入
            },
            parameters=[],
            metadata={
                "pricing": pricing,
                "model_type": model_config.model_type,
                "compatible_api": model_config.compatible_api,
                "tier": model_config.tier,
                "priority": model_config.priority,
                "fallback_model_id": model_config.fallback_model_id,
                # 供运行时上下文控制消费：输入窗口（记忆/上下文裁剪预算）与输出上限
                "context_window": context_window,
                "max_output_tokens": max_output_tokens,
            },
        )
