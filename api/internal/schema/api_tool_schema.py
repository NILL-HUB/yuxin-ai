from wtforms import Form
from wtforms import StringField, ValidationError
from wtforms.validators import DataRequired,Length,URL, Optional
from .schema import ListField
from marshmallow import Schema,fields,pre_dump
from internal.lib.asset_url_resolver import refresh_asset_url
from internal.model import ApiToolProvider,ApiTool
from internal.lib.helper import datetime_to_timestamp
from pkg.paginator import PaginatorReq

class ValidateOpenAPISchemaReq(Form):
    """校验OpenAPI规范字符串请求"""
    openapi_schema = StringField("openapi_schema",validators=[
        DataRequired(message="openapi_schema字符串不能为空")
    ])

class GetApiToolProvidersWithPageReq(PaginatorReq):
    """获取API工具提供者分页列表请求"""
    search_word = StringField("search_word",validators=[
        Optional()
    ])
class CreateApiToolReq(Form):
    """创建自定义API工具请求"""
    name = StringField(
        "name",validators=[
            DataRequired(message="工具提供者的名字不能为空"),
            Length(min=1,max=30,message="工具提供者的名字长度为1~30之间")
        ]
    )
    icon = StringField("icon",validators=[
        DataRequired(message="工具提供者的图标不能为空"),
        URL(message="工具提供者的图标必须是URL链接")
    ])
    openapi_schema = StringField("opennapi_schema",validators=[
        DataRequired(message="openapi_schema字符串不能为空")
    ])
    headers = ListField("headers",default=[])
    task_keywords = ListField("task_keywords", default=[])

    @classmethod
    def validate_headers(cls,form,field):
        """校验headers请求的数据是否正确 涵盖列表校验 列表元素校验"""
        for header in field.data:
            if not isinstance(header,dict):
                raise ValidationError("headers里的每一格元素都必须是字典")
            # secret=false 表示普通请求头（明文）；缺省/true 表示认证凭证（加密）
            if set(header.keys()) not in ({"key", "value"}, {"key", "value", "secret"}):
                raise ValidationError(
                    "headers 的元素必须包含 key、value，可选 secret（布尔）"
                )
            if "secret" in header and not isinstance(header.get("secret"), bool):
                raise ValidationError("headers 的 secret 必须是布尔值")

    def validate_task_keywords(self, field):
        """校验 task_keywords 必须是字符串列表。"""
        if field.data in (None, []):
            return
        if not isinstance(field.data, list):
            raise ValidationError("task_keywords 必须是数组")
        for kw in field.data:
            if not isinstance(kw, str):
                raise ValidationError("task_keywords 里的每个元素都必须是字符串")

class UpdateApiToolProviderReq(Form):
    """更新API工具提供者请求"""
    name = StringField(
        "name", validators=[
            DataRequired(message="工具提供者的名字不能为空"),
            Length(min=1, max=30, message="工具提供者的名字长度为1~30之间")
        ]
    )
    icon = StringField("icon", validators=[
        DataRequired(message="工具提供者的图标不能为空"),
        URL(message="工具提供者的图标必须是URL链接")
    ])
    openapi_schema = StringField("opennapi_schema", validators=[
        DataRequired(message="openapi_schema字符串不能为空")
    ])
    headers = ListField("headers",default=[])
    task_keywords = ListField("task_keywords", default=[])

    @classmethod
    def validate_headers(cls, form, field):
        """校验headers请求的数据是否正确 涵盖列表校验 列表元素校验"""
        for header in field.data:
            if not isinstance(header, dict):
                raise ValidationError("headers里的每一格元素都必须是字典")
            # secret=false 表示普通请求头（明文）；缺省/true 表示认证凭证（加密）
            if set(header.keys()) not in ({"key", "value"}, {"key", "value", "secret"}):
                raise ValidationError(
                    "headers 的元素必须包含 key、value，可选 secret（布尔）"
                )
            if "secret" in header and not isinstance(header.get("secret"), bool):
                raise ValidationError("headers 的 secret 必须是布尔值")

    def validate_task_keywords(self, field):
        """校验 task_keywords 必须是字符串列表。"""
        if field.data in (None, []):
            return
        if not isinstance(field.data, list):
            raise ValidationError("task_keywords 必须是数组")
        for kw in field.data:
            if not isinstance(kw, str):
                raise ValidationError("task_keywords 里的每个元素都必须是字符串")
class GetApiToolProviderResp(Schema):
    """获取API工具提供者响应信息"""
    id = fields.UUID()
    name = fields.String()
    icon = fields.String()
    openapi_schema = fields.String()
    headers = fields.List(fields.Dict,dump_default=[])
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self,data:ApiToolProvider,**kwargs):
        return {
            "id":data.id,
            "name":data.name,
            "icon":data.icon,
            "openapi_schema":data.openapi_schema,
            "headers":data.headers,
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at)
        }

class GetApiToolResp(Schema):
    """获取API工具参数详情响应"""
    id = fields.UUID()
    name = fields.String()
    description = fields.String()
    inputs = fields.List(fields.Dict, dump_default=[])
    task_keywords = fields.List(fields.String(), dump_default=[])
    # 执行引擎与端点状态（2026-12-10）：搜索端点 engine='search'
    engine = fields.String(dump_default="http")
    adapter_key = fields.String(dump_default="")
    priority = fields.Integer(dump_default=0)
    enabled = fields.Boolean(dump_default=True)
    provider = fields.Dict()

    @pre_dump
    def process_data(self,data:ApiTool,**kwargs):
        provider = data.provider
        return {
            "id":data.id,
            "name":data.name,
            "description":data.description,
            "inputs":[{k: v for k, v in parameter.items() if k != "in"} for parameter in data.parameters],
            "task_keywords": data.task_keywords or [],
            "engine": getattr(data, "engine", "http") or "http",
            "adapter_key": getattr(data, "adapter_key", "") or "",
            "priority": int(getattr(data, "priority", 0) or 0),
            "enabled": bool(getattr(data, "enabled", True)),
            "provider": {
                "id": provider.id,
                "name": provider.name,
                "icon": refresh_asset_url(provider.icon),
                "description": provider.description,
                "headers": provider.headers
            }
        }

class GetApiToolProvidersWithPageResp(Schema):
    """获取API工具提供者分页列表数据响应"""
    id = fields.UUID()
    name = fields.String()
    icon = fields.String()
    description = fields.String()
    headers = fields.List(fields.Dict,dump_default=[])
    tools = fields.List(fields.Dict,dump_default=[])
    creator_name = fields.String(dump_default="")
    creator_avatar = fields.String(dump_default="")
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self,data:ApiToolProvider,**kwargs):
        tools = data.tools
        return {
            "id": data.id,
            "name": data.name,
            "icon": refresh_asset_url(data.icon),
            "description": data.description,
            "headers": data.headers,
            "tools": [{
                "id": tool.id,
                "description": tool.description,
                "name": tool.name,
                "inputs": [{k: v for k,  v in parameter.items() if k != "in"} for parameter in tool.parameters],
                # 执行引擎与端点状态（2026-12-10）：搜索端点 engine='search'，
                # admin 工具页据此打「搜索端点」标签；缺字段会让前端看不到端点类型。
                "engine": getattr(tool, "engine", "http") or "http",
                "adapter_key": getattr(tool, "adapter_key", "") or "",
                "priority": int(getattr(tool, "priority", 0) or 0),
                "enabled": bool(getattr(tool, "enabled", True)),
            } for tool in tools],
            "creator_name": getattr(data, "_creator_name", "") or (data.account.name if data.account else ""),
            "creator_avatar": data.account.avatar if data.account else "",
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at)
        }
