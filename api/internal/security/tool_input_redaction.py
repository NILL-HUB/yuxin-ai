"""工具入参脱敏（确认记录 / 审计 / 实时流展示的唯一入口）。

账号设置类工具会把当前密码、新密码、邮箱验证码作为入参传给服务层；这些值
**不能**落进 `tool_confirmation.tool_input`、审计日志或前端工具卡。模型上下文
里仍然需要这些值才能执行（用户是在对话里提供的），所以这里只做“落库/回显”
侧的统一脱敏，不改变工具实际执行时的入参。

两层脱敏（缺一不可）：
1. **按键名**：``password`` / ``token`` / ``验证码`` 等键整个值替换为 ``***``；
2. **按值的形态**：键名正常但值是证件号/银行卡/手机号时，走
   ``text_redaction.redact_sensitive_text`` —— 例如用户让 Agent「把身份证号
   记到台账」，``ledger`` 工具的 ``value`` 参数值里就是身份证号，只按键名
   脱敏会原样落进审计记录。
"""

from __future__ import annotations

from typing import Any

from internal.security.text_redaction import redact_sensitive_text

REDACTED = "***"

# 按工具精确声明敏感参数（避免把 execute_code 的 `code` 等正常参数误脱敏）
SENSITIVE_PARAMS_BY_TOOL: dict[str, frozenset[str]] = {
    "account_change_email": frozenset({"current_password", "code"}),
    "account_change_password": frozenset({"current_password", "new_password"}),
    "account_setup_privacy": frozenset({"pin", "current_pin"}),
}

# **操作目标**豁免：这些键的值就是用户本次要变更/确认的对象，必须在确认卡
# 与审计里原样可见——否则用户无法核对「我到底在把邮箱改成哪个」，属于防呆
# 缺失（把 new@example.com 抹成 [邮箱已隐藏]，用户只能盲确认）。
# 只豁免「值形态脱敏」，不豁免上面的「敏感键整体脱敏」。
VALUE_SHAPE_EXEMPT_PARAMS_BY_TOOL: dict[str, frozenset[str]] = {
    "account_change_email": frozenset({"new_email"}),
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


def _is_value_shape_exempt(tool_name: str, key: str) -> bool:
    """该键的值是否豁免「按形态脱敏」（见 VALUE_SHAPE_EXEMPT_PARAMS_BY_TOOL）。"""
    return str(key or "").lower() in VALUE_SHAPE_EXEMPT_PARAMS_BY_TOOL.get(
        str(tool_name or ""), frozenset()
    )


def redact_value(tool_name: str, value: Any, *, key: str = "") -> Any:
    """递归脱敏：敏感键整个替换；其余字符串按值的形态（证件/卡号/手机号）脱敏。

    ``key`` 是当前值所在的键名，用于判断是否属于「操作目标」豁免项。
    """
    if isinstance(value, dict):
        return {
            item_key: (
                REDACTED
                if _is_sensitive_key(tool_name, str(item_key))
                else redact_value(tool_name, item, key=str(item_key))
            )
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(tool_name, item, key=key) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(tool_name, item, key=key) for item in value)
    if isinstance(value, str):
        if _is_value_shape_exempt(tool_name, key):
            return value
        return redact_sensitive_text(value)
    return value


def redact_tool_input(tool_name: str, tool_input: dict | None) -> dict:
    """返回脱敏后的工具入参副本（不修改原对象，工具执行仍用原值）。"""
    if not isinstance(tool_input, dict):
        return {}
    return redact_value(str(tool_name or ""), dict(tool_input))
