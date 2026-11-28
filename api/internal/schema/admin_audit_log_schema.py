from wtforms import Form
from marshmallow import Schema, fields
from wtforms import IntegerField, StringField
from wtforms.validators import Length, NumberRange, Optional


class GetAuditLogsReq(Form):
    action = StringField("action", default="", validators=[Optional(), Length(max=255)])
    resource_type = StringField("resource_type", default="", validators=[Optional(), Length(max=255)])
    admin_user_id = StringField("admin_user_id", default="", validators=[Optional(), Length(max=64)])
    start_time = IntegerField("start_time", default=0, validators=[Optional(), NumberRange(min=0, max=21474836470)])
    end_time = IntegerField("end_time", default=0, validators=[Optional(), NumberRange(min=0, max=21474836470)])
    current_page = IntegerField("current_page", default=1, validators=[Optional(), NumberRange(min=1, max=9999)])
    page_size = IntegerField("page_size", default=20, validators=[Optional(), NumberRange(min=1, max=50)])


class AuditLogResp(Schema):
    id = fields.String()
    admin_user_id = fields.String(allow_none=True)
    admin_user_name = fields.String(allow_none=True)
    account_id = fields.String(allow_none=True)
    account_name = fields.String(allow_none=True)
    action = fields.String()
    # 后端唯一权威语义标签（前端直接展示，未知动作也是中文兜底）
    action_label = fields.String(dump_default="")
    resource_type = fields.String()
    resource_label = fields.String(dump_default="")
    resource_id = fields.String()
    resource_name = fields.String()
    # 操作者身份（设计 §9）：actor_type 区分人工 vs Agent 代操作；
    # agent_name 是 agent_id 的派生展示名（由 service 回源补齐）。
    actor_type = fields.String(dump_default="human")
    agent_id = fields.String(allow_none=True)
    agent_name = fields.String(dump_default="")
    ip = fields.String()
    user_agent = fields.String()
    before_data = fields.Dict()
    after_data = fields.Dict()
    created_at = fields.Integer()


class AuditLogPageResp(Schema):
    list = fields.List(fields.Nested(AuditLogResp))
    paginator = fields.Dict()
