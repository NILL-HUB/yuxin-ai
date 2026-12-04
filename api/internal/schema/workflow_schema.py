from marshmallow import Schema, fields
from wtforms import Form
from wtforms import BooleanField, StringField
from wtforms.validators import DataRequired, Length, Regexp, URL, Optional, AnyOf, ValidationError
from internal.core.workflow.entities.workflow_entity import WORKFLOW_CONFIG_NAME_PATTERN
from internal.schema import DictField, ListField


class CreateWorkflowReq(Form):
    """创建工作流基础请求"""
    name = StringField("name", validators=[
        DataRequired("工作流名称不能为空"),
        Length(max=50, message="工作流名称长度不能超过50"),
    ])
    tool_call_name = StringField("tool_call_name", validators=[
        DataRequired("英文名称不能为空"),
        Length(max=50, message="英文名称不能超过50个字符"),
        Regexp(WORKFLOW_CONFIG_NAME_PATTERN, message="英文名称仅支持字母、数字和下划线，且以字母/下划线为开头")
    ])
    icon = StringField("icon", validators=[
        DataRequired("工作流图标不能为空"),
        URL(message="工作流图标必须是图片URL地址"),
    ])
    description = StringField("description", validators=[
        DataRequired("工作流描述不能为空"),
        Length(max=1024, message="工作流描述不能超过1024个字符")
    ])
    task_keywords = ListField("task_keywords", default=[])

    def validate_task_keywords(self, field):
        """校验 task_keywords 必须是字符串列表。"""
        if field.data in (None, []):
            return
        if not isinstance(field.data, list):
            raise ValidationError("task_keywords 必须是数组")
        for kw in field.data:
            if not isinstance(kw, str):
                raise ValidationError("task_keywords 里的每个元素都必须是字符串")


class ImportWorkflowReq(Form):
    """导入工作流请求

    支持两种 body 格式：
    1. 信封格式（推荐）：{"json_data": {...}, "overwrite_name": false}
    2. 直接格式：直接 POST 导出的工作流 JSON（format=yujianwo-workflow），
       此时 overwrite_name 从查询参数 ?overwrite_name=true 读取。
    """
    json_data = DictField("json_data", default=None)
    overwrite_name = BooleanField("overwrite_name", default=False, validators=[Optional()])


class ImportWorkflowResp(Schema):
    """导入工作流响应结构"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    tool_call_name = fields.String(dump_default="")
    status = fields.String(dump_default="")
