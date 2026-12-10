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


class ResourcePoolConfig(Base):
    """**平台统一资源池**（模型 / 生成能力 / 工具资源共用一张表）。

    2026-12-10 重命名（原 `ModelPoolConfig` / 原表 `model_pool_config`）：这张表承载的
    不只是模型——`web_search` / `api_tool` 等**工具资源行**从一开始就在这里（API 工具的
    资源定义见 `api_tool_resource_service` 头注释），`scope` 全为 `platform`。
    表名与类名改为「资源池」以消除「工具价格挂在模型表上」的误解；
    `model_type` / `model_name` 等**字段名保留**（是资源通用字段的历史命名）。

    为什么工具价格不另建表：`PricingEngine` 只认这一张资源表
    （`billing_usage_event.resource_id` 即其外键语义），按次/按量/谷峰/缓存价/信用/对账
    共用同一内核；拆表会让账单、对账、调账、毛利全链路分叉成两套数据源。
    """
    __tablename__ = "resource_pool_config"
    # 约束/索引名沿用历史的 `model_pool_config_*`：迁移 zd4e5f6a7b8c 只重命名表，
    # PostgreSQL 不会连带重命名索引/约束；此处若写成新名会与库内实际名字不一致，
    # 让 alembic autogenerate 产生噪音差异。语义与表名解耦，索引名不代表表身份。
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
    # 计价形态：token=按 token（常规）/ per_call=按量（单价 × billing_unit）。显式字段，
    # 不再靠 model_type 推断；切换形态后另一形态的价格列保留但不参与计费。
    pricing_mode = Column(
        String(16), nullable=False, server_default=text("'token'::character varying")
    )
    # 按量计价的计量单位：call（次）/ second（秒）/ image（张）/ minute（分钟）等。
    # per_call 模式下 price_per_call/cost_per_call 的口径是「元/billing_unit」，
    # 例如数字人按秒：billing_unit=second、price_per_call=0.9（元/秒）。
    billing_unit = Column(
        String(32), nullable=False, server_default=text("'call'::character varying")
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
    # 最大输入长度：送入模型的 prompt/context 上限，用于上下文裁剪与记忆预算
    max_input_tokens = Column(Integer, nullable=False, server_default=text("0"))
    # 最大输出长度：模型生成内容的上限，注入 LLM 调用作为 max_tokens 输出参数
    max_output_tokens = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(64), nullable=False, server_default=text("'active'::character varying"))
    model_type = Column(String(32), nullable=False, server_default=text("'chat'::character varying"))
    # 资源作用域：platform=平台级（所有账号可用）；account=账号私有（如用户创建的 API 工具）
    scope = Column(String(16), nullable=False, server_default=text("'platform'::character varying"))
    account_id = Column(UUID, nullable=True)
    # 非模型资源的定义（OpenAPI schema / 非敏感 header / 命令等）；模型资源为空对象
    resource_config = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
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
    # 资源类型（chat/embedding/web_search/api_tool...）：KEY 行自带，列表直接展示，
    # 前端不再按 provider 前缀反推（那是推断，不是权威）。
    resource_kind = Column(String(32), nullable=False, server_default=text("'chat'::character varying"))
    # 多字段凭证：schema 声明字段（name/label/secret），credentials_encrypted 存逐字段密文。
    # 单 secret 资源（LLM/搜索）继续用 key_value_encrypted，保持兼容。
    credential_schema = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    credentials_encrypted = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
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


# ── 兼容别名（一次性过渡，2026-12-10）──────────────────────────────────────────
# 资源池从 `ModelPoolConfig` 重命名为 `ResourcePoolConfig`；全仓 290+ 处引用暂未改，
# 通过**同一类的别名**继续工作（不是子类，SQLAlchemy mapper 唯一）。
# 收编计划：随「资源池管理视图拆分」任务批量替换 import 后删除本别名，届时全仓只留
# `ResourcePoolConfig` 一个名字（见 docs/prerun 计划：2026-12-10-search-tool-domain.md）。
PATCH_RENAME_SCOPE = "resource-pool-rename"
ModelPoolConfig = ResourcePoolConfig
