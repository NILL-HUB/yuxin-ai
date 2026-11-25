from wtforms import Form
from marshmallow import Schema, fields
from wtforms import IntegerField, StringField
from wtforms.validators import AnyOf, InputRequired, Length, NumberRange, Optional

from internal.schema import ListField
from internal.entity.tool_inventory_entity import RISK_LEVEL_VALUES

RISK_LEVELS = list(RISK_LEVEL_VALUES)
SOURCE_TYPES = ["api_tool", "mcp", "skill", "cli", "builtin", "knowledge", "workflow", "agent_binding"]


class GetAdminToolGovernancePoliciesReq(Form):
    source_type = StringField("source_type", default="", validators=[Optional(), AnyOf(["", *SOURCE_TYPES])])
    risk_level = StringField("risk_level", default="", validators=[Optional(), AnyOf(["", *RISK_LEVELS])])
    enabled = StringField("enabled", default="", validators=[Optional(), AnyOf(["", "true", "false"])])
    keyword = StringField("keyword", default="", validators=[Optional(), Length(max=255)])
    current_page = IntegerField("current_page", default=1, validators=[Optional(), NumberRange(min=1, max=9999)])
    page_size = IntegerField("page_size", default=20, validators=[Optional(), NumberRange(min=1, max=100)])


class BatchUpdateToolGovernanceRiskReq(Form):
    policy_ids = ListField("policy_ids", validators=[InputRequired()])
    risk_level = StringField("risk_level", validators=[InputRequired(), AnyOf(RISK_LEVELS)])


class AdminToolGovernancePolicyResp(Schema):
    id = fields.String()
    tool_id = fields.String()
    tool_name = fields.String()
    source_type = fields.String()
    provider_id = fields.String()
    risk_level = fields.String()
    allowed_pools = fields.List(fields.String())
    enabled = fields.Boolean()
    require_confirmation = fields.Boolean()
    # 执行契约：空/None 表示沿用 ToolRuntime 默认策略
    execution_mode = fields.String(allow_none=True)
    timeout_kind = fields.String(allow_none=True)
    timeout_ms = fields.Integer(allow_none=True)
    cancellation_supported = fields.Boolean(allow_none=True)
    max_concurrency = fields.Integer(allow_none=True)
    description = fields.String()
    created_at = fields.Integer(allow_none=True)
    updated_at = fields.Integer(allow_none=True)


class AdminToolGovernancePolicyPageResp(Schema):
    list = fields.List(fields.Nested(AdminToolGovernancePolicyResp))
    paginator = fields.Dict()


class AdminToolGovernanceStatsResp(Schema):
    total = fields.Integer()
    enabled = fields.Integer()
    disabled = fields.Integer()
    enabled_rate = fields.Float()
    risk_distribution = fields.Dict()
    source_distribution = fields.Dict()


class AdminToolGovernanceBatchRiskResp(Schema):
    updated = fields.Integer()
    risk_level = fields.String()
