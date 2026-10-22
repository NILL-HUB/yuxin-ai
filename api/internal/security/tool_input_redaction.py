"""工具入参脱敏（确认记录 / 审计 / 实时流展示的唯一入口）。

账号设置类工具会把当前密码、新密码、邮箱验证码作为入参传给服务层；这些值
**不能**落进 `tool_confirmation.tool_input`、审计日志或前端工具卡。模型上下文
里仍然需要这些值才能执行（用户是在对话里提供的），所以这里只做“落库/回显”
侧的统一脱敏，不改变工具实际执行时的入参。
"""

from __future__ import annotations

from typing import Any

REDACTED = "***"

# 按工具精确声明敏感参数（避免把 execute_code 的 `code` 等正常参数误脱敏）
SENSITIVE_PARAMS_BY_TOOL: dict[str, frozenset[str]] = {
    "account_change_email": frozenset({"current_password", "code"}),
    "account_change_password": frozenset({"current_password", "new_password"}),
    "account_setup_privacy": frozenset({"pin", "current_pin"}),
}

# 通用高风险字段名（覆盖未来工具；仅做兜底）
SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "access_key",
    "token",
    "credential",
    "otp",
    "验证码",
    "密码",
    "密钥",
)


def _is_sensitive_key(tool_name: str, key: str) -> bool:
    normalized = str(key or "").lower()
    exact = SENSITIVE_PARAMS_BY_TOOL.get(str(tool_name or ""), frozenset())
    if normalized in exact:
        return True
    return any(fragment in normalized for fragment in SENSITIVE_KEY_FRAGMENTS)


def redact_value(tool_name: str, value: Any) -> Any:
    """递归脱敏嵌套结构中的敏感键。"""
    if isinstance(value, dict):
        return {
            key: (REDACTED if _is_sensitive_key(tool_name, str(key)) else redact_value(tool_name, item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(tool_name, item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(tool_name, item) for item in value)
    return value


def redact_tool_input(tool_name: str, tool_input: dict | None) -> dict:
    """返回脱敏后的工具入参副本（不修改原对象，工具执行仍用原值）。"""
    if not isinstance(tool_input, dict):
        return {}
    return redact_value(str(tool_name or ""), dict(tool_input))
