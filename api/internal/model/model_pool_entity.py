from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UUID,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ModelPoolConfig(Base):
    __tablename__ = "model_pool_config"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_model_pool_config_id"),
        Index("model_pool_config_provider_idx", "provider"),
        Index("model_pool_config_status_idx", "status"),
        Index("model_pool_config_tier_idx", "tier"),
        Index("ix_model_pool_config_provider_model", "provider", "model_name"),
        Index("ix_model_pool_config_model_type", "model_type"),
    )

    id = Column(UUID, nullable=False, default=uuid4, server_default=text("uuid_generate_v4()"))
    provider = Column(String(128), nullable=False)
    model_name = Column(String(255), nullable=False)
    display_name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(String(512), nullable=False, server_default=text("''::character varying"))
    tier = Column(String(64), nullable=False, server_default=text("'2'::character varying"))
    capabilities = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 输入/输出拆分价格（每 1k token）；为 0 时回退 price_per_1k_tokens，便于分档控成本
    input_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    output_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 成本基准（每 1k token 人民币）：仅用于对账/毛利/告警，不参与用户扣费
    input_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    output_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 按次计价（元/次）：按次形态模型（image_generation / video_generation / tts / asr / ocr）
    # 与搜索供应商（model_type=web_search）使用；>0 时计价引擎走按次分支，忽略 token 价格列
    price_per_call = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    cost_per_call = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 计价形态：token=按 token（常规）/ per_call=按次。显式字段，不再靠 model_type 推断；
    # 切换形态后另一形态的价格列保留但不参与计费。
    pricing_mode = Column(
        String(16), nullable=False, server_default=text("'token'::character varying")
    )
    # 按次计价的峰/谷档价格（元/次）；未配置时回退 price_per_call/cost_per_call
    peak_price_per_call = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    peak_cost_per_call = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    valley_price_per_call = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    valley_cost_per_call = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰谷计价开关：开启后按 peak_windows 分时段计费
    peak_valley_enabled = Column(Boolean, nullable=False, server_default=text("false"))
    # 缓存计价开关：开启后缓存命中 token 按缓存价计费
    cache_pricing_enabled = Column(Boolean, nullable=False, server_default=text("false"))
    # 缓存输入售价（每 1k token）
    input_cached_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 缓存输入成本（每 1k token，人民币）
    input_cached_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰档输入售价（每 1k token）
    peak_input_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰档输出售价（每 1k token）
    peak_output_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰档缓存输入售价（每 1k token）
    peak_input_cached_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰档输入成本（每 1k token，人民币）
    peak_input_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰档输出成本（每 1k token，人民币）
    peak_output_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰档缓存输入成本（每 1k token，人民币）
    peak_input_cached_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 谷档输入售价（每 1k token）
    valley_input_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 谷档输出售价（每 1k token）
    valley_output_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 谷档缓存输入售价（每 1k token）
    valley_input_cached_price_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 谷档输入成本（每 1k token，人民币）
    valley_input_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 谷档输出成本（每 1k token，人民币）
    valley_output_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 谷档缓存输入成本（每 1k token，人民币）
    valley_input_cached_cost_per_1k_tokens = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    # 峰谷窗口 JSON：如 [{"start":"08:00","end":"23:00"}]
    peak_windows = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # max_tokens: 历史兼容字段（总上下文窗口），新版本使用 max_input_tokens / max_output_tokens 拆分控制
    max_tokens = Column(Integer, nullable=False, server_default=text("0"))
    # 最大输入长度：送入模型的 prompt/context 上限，用于上下文裁剪与记忆预算
    max_input_tokens = Column(Integer, nullable=False, server_default=text("0"))
    # 最大输出长度：模型生成内容的上限，注入 LLM 调用作为 max_tokens 输出参数
    max_output_tokens = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(64), nullable=False, server_default=text("'active'::character varying"))
    model_type = Column(String(32), nullable=False, server_default=text("'chat'::character varying"))
    compatible_api = Column(String(32), nullable=False, server_default=text("'openai'::character varying"))
    fallback_model_id = Column(String(36), nullable=True)
    priority = Column(Integer, nullable=False, server_default=text("0"))
    # embedding 模型专属：向量维度（仅 model_type='embedding' 时有意义）
    # 0 或 NULL 表示未配置，由 EmbeddingsService 内置字典兜底识别
    embedding_dimension = Column(Integer, nullable=True, server_default=text("0"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))


class ModelKeyConfig(Base):
    __tablename__ = "model_key_config"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_model_key_config_id"),
        Index("model_key_config_provider_idx", "provider"),
        Index("model_key_config_status_idx", "status"),
        Index("model_key_config_model_id_idx", "model_id"),
        Index("model_key_config_expires_at_idx", "expires_at"),
    )

    id = Column(UUID, nullable=False, default=uuid4, server_default=text("uuid_generate_v4()"))
    provider = Column(String(128), nullable=False)
    key_alias = Column(String(255), nullable=False)
    key_value_encrypted = Column(Text, nullable=False, server_default=text("''::text"))
    tenant_quota = Column(Numeric(12, 4), nullable=False, server_default=text("0.0000"))
    status = Column(String(64), nullable=False, server_default=text("'active'::character varying"))
    failure_count = Column(Integer, nullable=False, server_default=text("0"))
    last_used_at = Column(DateTime, nullable=True)
    # 自动熔断开启时间（record_key_failure 写入）；仅冷却恢复读取。
    # 为 NULL 表示「非自动熔断」（含 admin 手动拉闸）：不参与冷却恢复，保持其状态。
    circuit_opened_at = Column(DateTime, nullable=True)
    effective_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    used_credits = Column(Numeric(12, 4), nullable=False, server_default=text("0.0000"))
    model_id = Column(String(36), nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))


class ModelTierPolicy(Base):
    __tablename__ = "model_tier_policy"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_model_tier_policy_id"),
        Index("model_tier_policy_code_idx", "tier_code", unique=True),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # tier_code: 数字字符串标识（"1","2","3"...），用户可自定义
    tier_code = Column(String(64), nullable=False)
    # tier_name: 显示名（如"经济型"、"标准型"），用户可自定义
    tier_name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    # sort_order: 排序序号，数字越小越靠前
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    allowed_models = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    default_model = Column(String(255), nullable=False, server_default=text("''::character varying"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))


class CostPolicy(Base):
    __tablename__ = "cost_policy"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_cost_policy_id"),
        Index("cost_policy_name_idx", "policy_name", unique=True),
        Index("cost_policy_tier_idx", "model_tier"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    policy_name = Column(String(255), nullable=False)
    model_tier = Column(String(64), nullable=False, server_default=text("'2'::character varying"))
    max_cost_per_request = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    billing_mode = Column(String(64), nullable=False, server_default=text("'token'::character varying"))
    upgrade_threshold = Column(Numeric(12, 6), nullable=False, server_default=text("0.000000"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
