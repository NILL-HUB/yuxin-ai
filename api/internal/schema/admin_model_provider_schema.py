# api/internal/schema/admin_model_provider_schema.py
from wtforms import Form
from marshmallow import Schema, fields
from wtforms import BooleanField, IntegerField, StringField
from wtforms.validators import AnyOf, InputRequired, Length, Optional

from internal.schema import ListField
# 模型类型枚举单一权威在 admin_model_pool_schema（此处仅转出，避免两处硬编码漂移）
from internal.schema.admin_model_pool_schema import MODEL_TYPES  # noqa: F401

PROVIDER_STATUSES = ["active", "disabled"]
COMPATIBLE_APIS = ["openai", "claude"]


class GetAdminModelProvidersReq(Form):
    search = StringField("search", default="", validators=[Optional(), Length(max=255)])
    status = StringField("status", default="", validators=[Optional(), AnyOf(["", *PROVIDER_STATUSES])])
    current_page = IntegerField("current_page", default=1, validators=[Optional()])
    page_size = IntegerField("page_size", default=20, validators=[Optional()])


class CreateAdminModelProviderReq(Form):
    name = StringField("name", validators=[InputRequired(), Length(min=1, max=128)])
    label = StringField("label", validators=[InputRequired(), Length(min=1, max=255)])
    description = StringField("description", default="", validators=[Optional(), Length(max=2000)])
    icon = StringField("icon", default="", validators=[Optional(), Length(max=512)])
    background = StringField("background", default="#FFFFFF", validators=[Optional(), Length(max=32)])
    default_base_url = StringField("default_base_url", validators=[InputRequired(), Length(min=1, max=512)])
    is_full_url = BooleanField("is_full_url", default=False)
    supported_model_types = ListField(
        StringField("supported_model_types", validators=[Optional(), AnyOf(MODEL_TYPES)])
    )
    # JSON 文本（请求头键值对；值支持 {session_id} 占位符），service 层解析校验
    extra_headers = StringField("extra_headers", default="", validators=[Optional(), Length(max=4096)])
    status = StringField("status", default="active", validators=[Optional(), AnyOf(PROVIDER_STATUSES)])


class UpdateAdminModelProviderReq(Form):
    label = StringField("label", validators=[Optional(), Length(min=1, max=255)])
    description = StringField("description", validators=[Optional(), Length(max=2000)])
    icon = StringField("icon", validators=[Optional(), Length(max=512)])
    background = StringField("background", validators=[Optional(), Length(max=32)])
    default_base_url = StringField("default_base_url", validators=[Optional(), Length(min=1, max=512)])
    is_full_url = BooleanField("is_full_url", default=False)
    supported_model_types = ListField(
        StringField("supported_model_types", validators=[Optional(), AnyOf(MODEL_TYPES)])
    )
    # JSON 文本（请求头键值对；值支持 {session_id} 占位符），service 层解析校验
    extra_headers = StringField("extra_headers", default="", validators=[Optional(), Length(max=4096)])
    status = StringField("status", validators=[Optional(), AnyOf(PROVIDER_STATUSES)])


class SetAdminModelProviderStatusReq(Form):
    status = StringField("status", validators=[InputRequired(), AnyOf(PROVIDER_STATUSES)])


class AdminModelProviderResp(Schema):
    id = fields.String()
    name = fields.String()
    label = fields.String()
    description = fields.String()
    icon = fields.String()
    background = fields.String()
    default_base_url = fields.String()
    is_full_url = fields.Boolean()
    supported_model_types = fields.List(fields.String())
    extra_headers = fields.Dict()
    status = fields.String()
    model_count = fields.Integer()
    created_at = fields.Integer()
    updated_at = fields.Integer()


class AdminModelProviderPageResp(Schema):
    list = fields.List(fields.Nested(AdminModelProviderResp))
    paginator = fields.Dict()


class AdminModelProviderOptionResp(Schema):
    id = fields.String()
    name = fields.String()
    label = fields.String()
    description = fields.String()
    default_base_url = fields.String()
    is_full_url = fields.Boolean()
    supported_model_types = fields.List(fields.String())


class AdminModelProviderOptionsResp(Schema):
    options = fields.List(fields.Nested(AdminModelProviderOptionResp))
