from wtforms import Form
from marshmallow import Schema, fields
from wtforms import IntegerField, StringField
from wtforms.validators import AnyOf, InputRequired, Length, NumberRange, Optional

from internal.schema import DictField, ListField

MODEL_STATUSES = ["active", "disabled"]
KEY_STATUSES = ["active", "disabled", "circuit_open"]
# 档位改为数据库动态管理，不再硬编码 MODEL_TIERS
MODEL_TYPES = [
    "chat", "embedding", "multimodal",
    "image_generation", "video_generation", "ocr", "tts", "asr", "rerank",
    "visual_embedding",
    # 搜索供应商（按次计价的能力行；执行适配器见 web_search.SEARCH_PROVIDER_ADAPTERS）
    "web_search",
    # API 工具资源（按次计价；执行适配器见 api_tools/providers/api_provider_manager）
    "api_tool",
]
COMPATIBLE_APIS = ["openai", "claude"]

# embedding 模型可选维度（与 EmbeddingTableRouter.SUPPORTED_DIMENSIONS 对齐）
EMBEDDING_DIMENSIONS = [512, 768, 1024, 1280, 1536, 2048, 2560, 3072, 4096, 8192]


class GetAdminModelsReq(Form):
    search = StringField("search", default="", validators=[Optional(), Length(max=255)])
    provider = StringField("provider", default="", validators=[Optional(), Length(max=128)])
    tier = StringField("tier", default="", validators=[Optional(), Length(max=64)])
    status = StringField("status", default="", validators=[Optional(), AnyOf(["", *MODEL_STATUSES])])
    model_type = StringField("model_type", default="", validators=[Optional(), AnyOf(["", *MODEL_TYPES])])
    current_page = IntegerField("current_page", default=1, validators=[Optional(), NumberRange(min=1, max=9999)])
    page_size = IntegerField("page_size", default=20, validators=[Optional(), NumberRange(min=1, max=100)])


class CreateAdminModelReq(Form):
    provider = StringField("provider", validators=[InputRequired(), Length(max=128)])
    model_name = StringField("model_name", validators=[InputRequired(), Length(max=255)])
    display_name = StringField("display_name", default="", validators=[Optional(), Length(max=255)])
    tier = StringField("tier", default="2", validators=[Optional(), Length(max=64)])
    capabilities = ListField("capabilities", default=[])
    price_per_1k_tokens = StringField("price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    input_price_per_1k_tokens = StringField("input_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    output_price_per_1k_tokens = StringField("output_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    max_input_tokens = IntegerField("max_input_tokens", default=0, validators=[Optional(), NumberRange(min=0, max=10_000_000)])
    max_output_tokens = IntegerField("max_output_tokens", default=0, validators=[Optional(), NumberRange(min=0, max=10_000_000)])
    status = StringField("status", default="active", validators=[Optional(), AnyOf(MODEL_STATUSES)])
    model_type = StringField("model_type", default="chat", validators=[Optional(), AnyOf(MODEL_TYPES)])
    compatible_api = StringField("compatible_api", default="openai", validators=[Optional(), AnyOf(COMPATIBLE_APIS)])
    peak_valley_enabled = StringField("peak_valley_enabled", default="false", validators=[Optional(), AnyOf(["true", "false", "1", "0"])])
    cache_pricing_enabled = StringField("cache_pricing_enabled", default="false", validators=[Optional(), AnyOf(["true", "false", "1", "0"])])
    peak_windows = StringField("peak_windows", default="[]", validators=[Optional(), Length(max=4096)])
    input_cached_price_per_1k_tokens = StringField("input_cached_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    input_cached_cost_per_1k_tokens = StringField("input_cached_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_price_per_1k_tokens = StringField("peak_input_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_output_price_per_1k_tokens = StringField("peak_output_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_cached_price_per_1k_tokens = StringField("peak_input_cached_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_cost_per_1k_tokens = StringField("peak_input_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_output_cost_per_1k_tokens = StringField("peak_output_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_cached_cost_per_1k_tokens = StringField("peak_input_cached_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_price_per_1k_tokens = StringField("valley_input_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_output_price_per_1k_tokens = StringField("valley_output_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_cached_price_per_1k_tokens = StringField("valley_input_cached_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_cost_per_1k_tokens = StringField("valley_input_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_output_cost_per_1k_tokens = StringField("valley_output_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_cached_cost_per_1k_tokens = StringField("valley_input_cached_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    # 按次计价（元/次）：按次形态模型（image/video/tts/asr/ocr）与搜索供应商（web_search）
    price_per_call = StringField("price_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    cost_per_call = StringField("cost_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    # 计价形态：token（常规，按 token）/ per_call（按量）；单次同样支持峰/谷档
    pricing_mode = StringField("pricing_mode", default="token", validators=[Optional(), AnyOf(["token", "per_call"])])
    # 按量单位：call / second / image / minute；per_call 时价格列口径为「元/该单位」
    billing_unit = StringField("billing_unit", default="call", validators=[Optional(), Length(max=32)])
    # 按量分档（2026-12-02）：如 Seedream-5.5 按单张像素三档计价。
    # 结构：[{"max": 2.61, "price": 0.13, "cost": 0.13, "label": "P≤2.61M"}, ...]
    # 按 max 升序匹配，取第一个 meter_value <= max；超出最高档按最高档。
    # 存 resource_config.quantity_tiers（JSONB，无需迁移）。
    quantity_tiers = ListField(
        "quantity_tiers", validators=[Optional()], default=list
    )
    peak_price_per_call = StringField("peak_price_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_cost_per_call = StringField("peak_cost_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_price_per_call = StringField("valley_price_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_cost_per_call = StringField("valley_cost_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    # embedding_dimension 由后端自动探测（调用 API 探测实际维度），不接受前端传入


class UpdateAdminModelReq(Form):
    provider = StringField("provider", validators=[Optional(), Length(max=128)])
    model_name = StringField("model_name", validators=[Optional(), Length(max=255)])
    display_name = StringField("display_name", validators=[Optional(), Length(max=255)])
    tier = StringField("tier", validators=[Optional(), Length(max=64)])
    capabilities = ListField("capabilities", default=[])
    price_per_1k_tokens = StringField("price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    input_price_per_1k_tokens = StringField("input_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    output_price_per_1k_tokens = StringField("output_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    max_input_tokens = IntegerField("max_input_tokens", default=0, validators=[Optional(), NumberRange(min=0, max=10_000_000)])
    max_output_tokens = IntegerField("max_output_tokens", default=0, validators=[Optional(), NumberRange(min=0, max=10_000_000)])
    status = StringField("status", validators=[Optional(), AnyOf(MODEL_STATUSES)])
    model_type = StringField("model_type", validators=[Optional(), AnyOf(MODEL_TYPES)])
    compatible_api = StringField("compatible_api", default="openai", validators=[Optional(), AnyOf(COMPATIBLE_APIS)])
    peak_valley_enabled = StringField("peak_valley_enabled", default="false", validators=[Optional(), AnyOf(["true", "false", "1", "0"])])
    cache_pricing_enabled = StringField("cache_pricing_enabled", default="false", validators=[Optional(), AnyOf(["true", "false", "1", "0"])])
    peak_windows = StringField("peak_windows", default="[]", validators=[Optional(), Length(max=4096)])
    input_cached_price_per_1k_tokens = StringField("input_cached_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    input_cached_cost_per_1k_tokens = StringField("input_cached_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_price_per_1k_tokens = StringField("peak_input_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_output_price_per_1k_tokens = StringField("peak_output_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_cached_price_per_1k_tokens = StringField("peak_input_cached_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_cost_per_1k_tokens = StringField("peak_input_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_output_cost_per_1k_tokens = StringField("peak_output_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_input_cached_cost_per_1k_tokens = StringField("peak_input_cached_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_price_per_1k_tokens = StringField("valley_input_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_output_price_per_1k_tokens = StringField("valley_output_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_cached_price_per_1k_tokens = StringField("valley_input_cached_price_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_cost_per_1k_tokens = StringField("valley_input_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_output_cost_per_1k_tokens = StringField("valley_output_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_input_cached_cost_per_1k_tokens = StringField("valley_input_cached_cost_per_1k_tokens", default="0.000000", validators=[Optional(), Length(max=32)])
    # 按次计价（元/次）：按次形态模型（image/video/tts/asr/ocr）与搜索供应商（web_search）
    price_per_call = StringField("price_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    cost_per_call = StringField("cost_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    # 计价形态：token（常规，按 token）/ per_call（按量）；单次同样支持峰/谷档
    pricing_mode = StringField("pricing_mode", default="token", validators=[Optional(), AnyOf(["token", "per_call"])])
    # 按量单位：call / second / image / minute；per_call 时价格列口径为「元/该单位」
    billing_unit = StringField("billing_unit", default="call", validators=[Optional(), Length(max=32)])
    # 按量分档（同创建）：[...{max,price,cost,label}...]，见 CreateAdminModelReq 注释
    quantity_tiers = ListField(
        "quantity_tiers", validators=[Optional()], default=list
    )
    peak_price_per_call = StringField("peak_price_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    peak_cost_per_call = StringField("peak_cost_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_price_per_call = StringField("valley_price_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    valley_cost_per_call = StringField("valley_cost_per_call", default="0.000000", validators=[Optional(), Length(max=32)])
    # embedding_dimension 由后端自动探测，不接受前端传入


class SetAdminModelStatusReq(Form):
    status = StringField("status", validators=[InputRequired(), AnyOf(MODEL_STATUSES)])


class GetAdminModelKeysReq(Form):
    provider = StringField("provider", default="", validators=[Optional(), Length(max=128)])
    status = StringField("status", default="", validators=[Optional(), AnyOf(["", *KEY_STATUSES])])
    current_page = IntegerField("current_page", default=1, validators=[Optional(), NumberRange(min=1, max=9999)])
    page_size = IntegerField("page_size", default=20, validators=[Optional(), NumberRange(min=1, max=100)])


class CreateAdminModelKeyReq(Form):
    provider = StringField("provider", validators=[InputRequired(), Length(max=128)])
    key_alias = StringField("key_alias", validators=[InputRequired(), Length(max=255)])
    key_value = StringField("key_value", validators=[InputRequired(), Length(min=1, max=4096)])
    tenant_quota = StringField("tenant_quota", default="0.0000", validators=[Optional(), Length(max=32)])
    status = StringField("status", default="active", validators=[Optional(), AnyOf(KEY_STATUSES)])


class UpdateAdminModelKeyReq(Form):
    key_alias = StringField("key_alias", validators=[Optional(), Length(max=255)])
    key_value = StringField("key_value", validators=[Optional(), Length(min=1, max=4096)])
    tenant_quota = StringField("tenant_quota", validators=[Optional(), Length(max=32)])
    status = StringField("status", validators=[Optional(), AnyOf(KEY_STATUSES)])


class SetAdminModelKeyStatusReq(Form):
    status = StringField("status", validators=[InputRequired(), AnyOf(KEY_STATUSES)])


class CreateAdminModelTierReq(Form):
    tier_code = StringField("tier_code", validators=[InputRequired(), Length(min=1, max=64)])
    tier_name = StringField("tier_name", validators=[InputRequired(), Length(min=1, max=128)])
    sort_order = IntegerField("sort_order", default=0, validators=[Optional(), NumberRange(min=0, max=9999)])
    allowed_models = ListField("allowed_models", default=[])
    default_model = StringField("default_model", default="", validators=[Optional(), Length(max=255)])


class UpdateAdminModelTierReq(Form):
    tier_name = StringField("tier_name", validators=[Optional(), Length(min=1, max=128)])
    sort_order = IntegerField("sort_order", validators=[Optional(), NumberRange(min=0, max=9999)])
    allowed_models = ListField("allowed_models", default=[])
    default_model = StringField("default_model", default="", validators=[Optional(), Length(max=255)])


class AdminModelResp(Schema):
    id = fields.String()
    provider = fields.String()
    model_name = fields.String()
    display_name = fields.String()
    description = fields.String(allow_none=True)
    tier = fields.String()
    capabilities = fields.List(fields.String())
    price_per_1k_tokens = fields.String()
    input_price_per_1k_tokens = fields.String()
    output_price_per_1k_tokens = fields.String()
    input_cost_per_1k_tokens = fields.String()
    output_cost_per_1k_tokens = fields.String()
    max_input_tokens = fields.Integer()
    max_output_tokens = fields.Integer()
    status = fields.String()
    model_type = fields.String()
    compatible_api = fields.String()
    peak_valley_enabled = fields.Boolean()
    cache_pricing_enabled = fields.Boolean()
    peak_windows = fields.String()
    input_cached_price_per_1k_tokens = fields.String()
    input_cached_cost_per_1k_tokens = fields.String()
    peak_input_price_per_1k_tokens = fields.String()
    peak_output_price_per_1k_tokens = fields.String()
    peak_input_cached_price_per_1k_tokens = fields.String()
    peak_input_cost_per_1k_tokens = fields.String()
    peak_output_cost_per_1k_tokens = fields.String()
    peak_input_cached_cost_per_1k_tokens = fields.String()
    valley_input_price_per_1k_tokens = fields.String()
    valley_output_price_per_1k_tokens = fields.String()
    valley_input_cached_price_per_1k_tokens = fields.String()
    valley_input_cost_per_1k_tokens = fields.String()
    valley_output_cost_per_1k_tokens = fields.String()
    valley_input_cached_cost_per_1k_tokens = fields.String()
    price_per_call = fields.String()
    cost_per_call = fields.String()
    pricing_mode = fields.String()
    billing_unit = fields.String()
    peak_price_per_call = fields.String()
    peak_cost_per_call = fields.String()
    valley_price_per_call = fields.String()
    valley_cost_per_call = fields.String()
    fallback_model_id = fields.String(allow_none=True)
    priority = fields.Integer()
    embedding_dimension = fields.Integer(allow_none=True)
    created_at = fields.Integer(allow_none=True)
    updated_at = fields.Integer(allow_none=True)


class AdminModelPageResp(Schema):
    list = fields.List(fields.Nested(AdminModelResp))
    paginator = fields.Dict()


class AdminModelKeyResp(Schema):
    id = fields.String()
    provider = fields.String()
    key_alias = fields.String()
    key_mask = fields.String()
    # 资源类型：chat / embedding / web_search / api_tool（后端权威字段）
    resource_kind = fields.String()
    has_credentials = fields.Boolean()
    credential_fields = fields.List(fields.String())
    tenant_quota = fields.String()
    status = fields.String()
    failure_count = fields.Integer()
    created_at = fields.Integer(allow_none=True)
    updated_at = fields.Integer(allow_none=True)


class AdminModelKeyPageResp(Schema):
    list = fields.List(fields.Nested(AdminModelKeyResp))
    paginator = fields.Dict()


class AdminModelTierResp(Schema):
    id = fields.String()
    tier_code = fields.String()
    tier_name = fields.String()
    sort_order = fields.Integer()
    allowed_models = fields.List(fields.String())
    default_model = fields.String()
    created_at = fields.Integer(allow_none=True)
    updated_at = fields.Integer(allow_none=True)


class AdminModelTierListResp(Schema):
    list = fields.List(fields.Nested(AdminModelTierResp))
