from datetime import UTC, datetime

from marshmallow import Schema, fields, pre_dump
from internal.model import Account
from internal.lib.helper import datetime_to_timestamp
from internal.lib.username_policy import next_user_no_change_at, user_no_change_month
from wtforms import Form
from wtforms import StringField, IntegerField
from wtforms.validators import AnyOf, DataRequired, regexp, Length, NumberRange, URL, Optional, Email
from pkg.password import password_pattern


def _resolve_user_no_next_change_at(changed_at) -> int:
    """用户ID下次可修改时间戳（0 = 当前可改）。

    同一北京自然月内改过 → 返回次月 1 日 00:00；跨月或从未改过 → 0。
    """
    if not changed_at:
        return 0
    now = datetime.now(UTC).replace(tzinfo=None)
    if user_no_change_month(changed_at) != user_no_change_month(now):
        return 0
    return datetime_to_timestamp(next_user_no_change_at(changed_at))


class AccountOAuthBindingResp(Schema):
    """账号 OAuth 绑定状态"""
    provider = fields.String(dump_default="")
    bound = fields.Boolean(dump_default=False)
    bound_at = fields.Integer(dump_default=0)

class GetCurrentUserResp(Schema):
    """获取当前登陆账号响应"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    username = fields.String(dump_default="")
    user_no = fields.String(dump_default="")
    # 用户ID下次可修改时间戳：0=当前可改（同一自然月内只能改一次）
    user_no_next_change_at = fields.Integer(dump_default=0)
    email = fields.String(dump_default="")
    email_verified = fields.Boolean(dump_default=False)
    phone = fields.String(dump_default="")
    phone_verified = fields.Boolean(dump_default=False)
    # 短信审批通知开关（审批页可关；默认开启）
    sms_notify_enabled = fields.Boolean(dump_default=True)
    # 短信审批通道是否就绪（未配置即停机：就绪前不显示开关）
    sms_notify_available = fields.Boolean(dump_default=False)
    avatar = fields.String(dump_default="")
    last_login_at = fields.Integer(dump_default=0)
    last_login_ip = fields.String(dump_default="")
    last_login_location = fields.String(dump_default="")
    created_at = fields.Integer(dump_default=0)
    password_set = fields.Boolean(dump_default=False)
    # 主题随账号跨设备；NULL = 该账号从未显式选过主题（前端保留本地缓存）
    theme = fields.String(allow_none=True, dump_default=None)
    privacy_enabled = fields.Boolean(dump_default=False)
    oauth_bindings = fields.List(fields.Nested(AccountOAuthBindingResp), dump_default=[])

    @pre_dump
    def process_data(self, data: Account | dict, **kwargs):
        def _timestamp(value):
            return datetime_to_timestamp(value)

        if isinstance(data, dict):
            oauth_bindings = []
            for binding in data.get("oauth_bindings", []) or []:
                oauth_bindings.append({
                    "provider": binding.get("provider", ""),
                    "bound": bool(binding.get("bound", False)),
                    "bound_at": _timestamp(binding.get("bound_at")),
                })

            return {
                "id": data.get("id"),
                "name": data.get("name", ""),
                "username": data.get("username", ""),
                "user_no": data.get("user_no", ""),
                "user_no_next_change_at": _resolve_user_no_next_change_at(
                    data.get("user_no_changed_at")
                ),
                "email": data.get("email", ""),
                "email_verified": bool(data.get("email_verified", False)),
                "phone": data.get("phone", ""),
                "phone_verified": bool(data.get("phone_verified", False)),
                "sms_notify_enabled": bool(data.get("sms_notify_enabled", True)),
                "sms_notify_available": bool(data.get("sms_notify_available", False)),
                "avatar": data.get("avatar", ""),
                "last_login_at": _timestamp(data.get("last_login_at")),
                "last_login_ip": data.get("last_login_ip", ""),
                "last_login_location": data.get("last_login_location", ""),
                "created_at": _timestamp(data.get("created_at")),
                "password_set": bool(data.get("password_set", False)),
                "theme": data.get("theme"),
                "privacy_enabled": bool(data.get("privacy_enabled", False)),
                "oauth_bindings": oauth_bindings,
            }

        return {
            "id": data.id,
            "name": data.name,
            "username": getattr(data, "username", ""),
            "user_no": getattr(data, "user_no", ""),
            "user_no_next_change_at": _resolve_user_no_next_change_at(
                getattr(data, "user_no_changed_at", None)
            ),
            "email": data.email,
            "email_verified": getattr(data, "email_verified_at", None) is not None,
            "phone": getattr(data, "phone", ""),
            "phone_verified": getattr(data, "phone_verified_at", None) is not None,
            "sms_notify_enabled": bool(getattr(data, "sms_notify_enabled", True)),
            "sms_notify_available": False,
            "avatar": data.avatar,
            "last_login_at": _timestamp(data.last_login_at),
            "last_login_ip": data.last_login_ip,
            "last_login_location": getattr(data, "last_login_location", ""),
            "created_at": _timestamp(data.created_at),
            "password_set": bool(getattr(data, "is_password_set", False)),
            "theme": None,
            "privacy_enabled": False,
            "oauth_bindings": [],
        }


class AccountSessionResp(Schema):
    """账号会话响应"""
    id = fields.UUID(dump_default="")
    current = fields.Boolean(dump_default=False)
    legacy = fields.Boolean(dump_default=False)
    device_name = fields.String(dump_default="")
    client_kind = fields.String(dump_default="")
    browser = fields.Dict(dump_default={})
    os = fields.Dict(dump_default={})
    device_model = fields.String(dump_default="")
    user_agent = fields.String(dump_default="")
    ip = fields.String(dump_default="")
    location = fields.String(dump_default="")
    created_at = fields.Integer(dump_default=0)
    last_active_at = fields.Integer(dump_default=0)
    expires_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: dict, **kwargs):
        return {
            "id": data.get("id"),
            "current": bool(data.get("current", False)),
            "legacy": bool(data.get("legacy", False)),
            "device_name": data.get("device_name", ""),
            "client_kind": data.get("client_kind", ""),
            "browser": data.get("browser", {}),
            "os": data.get("os", {}),
            "device_model": data.get("device_model", ""),
            "user_agent": data.get("user_agent", ""),
            "ip": data.get("ip", ""),
            "location": data.get("location", ""),
            "created_at": datetime_to_timestamp(data.get("created_at")),
            "last_active_at": datetime_to_timestamp(data.get("last_active_at")),
            "expires_at": datetime_to_timestamp(data.get("expires_at")),
        }


class GetAccountSessionsResp(Schema):
    """获取账号会话列表响应"""
    session_capable = fields.Boolean(dump_default=False)
    current_session_id = fields.UUID(allow_none=True, dump_default=None)
    sessions = fields.List(fields.Nested(AccountSessionResp), dump_default=[])


class AccountLoginHistoryResp(Schema):
    """账号登录历史响应"""
    id = fields.UUID(dump_default="")
    current = fields.Boolean(dump_default=False)
    legacy = fields.Boolean(dump_default=False)
    device_name = fields.String(dump_default="")
    client_kind = fields.String(dump_default="")
    browser = fields.Dict(dump_default={})
    os = fields.Dict(dump_default={})
    device_model = fields.String(dump_default="")
    user_agent = fields.String(dump_default="")
    ip = fields.String(dump_default="")
    location = fields.String(dump_default="")
    status = fields.String(dump_default="active")
    unusual_ip = fields.Boolean(dump_default=False)
    created_at = fields.Integer(dump_default=0)
    last_active_at = fields.Integer(dump_default=0)
    expires_at = fields.Integer(dump_default=0)
    revoked_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: dict, **kwargs):
        return {
            "id": data.get("id"),
            "current": bool(data.get("current", False)),
            "legacy": bool(data.get("legacy", False)),
            "device_name": data.get("device_name", ""),
            "client_kind": data.get("client_kind", ""),
            "browser": data.get("browser", {}),
            "os": data.get("os", {}),
            "device_model": data.get("device_model", ""),
            "user_agent": data.get("user_agent", ""),
            "ip": data.get("ip", ""),
            "location": data.get("location", ""),
            "status": data.get("status", "active"),
            "unusual_ip": bool(data.get("unusual_ip", False)),
            "created_at": datetime_to_timestamp(data.get("created_at")),
            "last_active_at": datetime_to_timestamp(data.get("last_active_at")),
            "expires_at": datetime_to_timestamp(data.get("expires_at")),
            "revoked_at": datetime_to_timestamp(data.get("revoked_at")),
        }


class GetAccountLoginHistoryResp(Schema):
    """获取账号登录历史响应"""
    history = fields.List(fields.Nested(AccountLoginHistoryResp), dump_default=[])
    total = fields.Integer(dump_default=0)
    current_page = fields.Integer(dump_default=1)
    page_size = fields.Integer(dump_default=20)


class GetAccountLoginHistoryReq(Form):
    """获取账号登录历史请求"""
    status = StringField("status", default="all", validators=[
        Optional(),
        AnyOf(["all", "active", "revoked", "expired", "legacy"], message="登录状态筛选值错误"),
    ])
    search = StringField("search", default="", validators=[
        Optional(),
        Length(max=255, message="搜索关键词长度不能超过255位"),
    ])
    current_page = IntegerField("current_page", default=1, validators=[
        Optional(),
        NumberRange(min=1, max=9999, message="当前页数的范围在1-9999"),
    ])
    page_size = IntegerField("page_size", default=5, validators=[
        Optional(),
        NumberRange(min=1, max=100, message="每页数据的条数范围在1-100"),
    ])


class UpdatePasswordReq(Form):
    """更新账号密码请求"""
    current_password = StringField("current_password", validators=[
        Optional(),
        Length(max=128, message="当前密码长度不能超过128位"),
    ])
    new_password = StringField("new_password", validators=[
        DataRequired(),
        regexp(regex=password_pattern, message="密码需包含字母和数字，可使用下划线、点等常规字符，长度6~32位")
    ])

class UpdateNameReq(Form):
    """更新账号名称请求"""
    name = StringField("avatar", validators=[
        DataRequired("账号名称不能为空"),
        Length(min=1, max=30, message="账号名称长度在1~30位")
    ])


class UpdateAvatarReq(Form):
    """更新账号头像请求"""
    avatar = StringField("avatar", validators=[
        DataRequired("账号头像不能为空"),
        URL("账号头像必须是URL图片地址"),
    ])


class SendChangeEmailCodeReq(Form):
    """发送换绑邮箱验证码请求"""
    email = StringField("email", validators=[
        DataRequired("邮箱不能为空"),
        Email("邮箱格式错误"),
        Length(min=3, max=254, message="邮箱长度在3~254之间"),
    ])


class UpdateEmailReq(Form):
    """更新账号邮箱请求"""
    email = StringField("email", validators=[
        DataRequired("邮箱不能为空"),
        Email("邮箱格式错误"),
        Length(min=3, max=254, message="邮箱长度在3~254之间"),
    ])
    code = StringField("code", validators=[
        DataRequired("验证码不能为空"),
        Length(min=6, max=6, message="验证码必须是6位数字"),
    ])
    current_password = StringField("current_password", validators=[
        Optional(),
        Length(max=128, message="当前密码长度不能超过128位"),
    ])
