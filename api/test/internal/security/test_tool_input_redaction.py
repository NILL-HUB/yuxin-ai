from internal.security.tool_input_redaction import REDACTED, redact_tool_input


def test_account_password_tool_redacts_both_passwords():
    redacted = redact_tool_input(
        "account_change_password",
        {"current_password": "old-pass", "new_password": "new-pass"},
    )
    assert redacted == {
        "current_password": REDACTED,
        "new_password": REDACTED,
    }


def test_account_email_tool_redacts_code_and_current_password():
    redacted = redact_tool_input(
        "account_change_email",
        {
            "op": "confirm",
            "new_email": "new@example.com",
            "code": "123456",
            "current_password": "old-pass",
        },
    )
    assert redacted["code"] == REDACTED
    assert redacted["current_password"] == REDACTED
    assert redacted["new_email"] == "new@example.com"


def test_non_sensitive_tool_code_is_not_redacted():
    redacted = redact_tool_input(
        "execute_code",
        {"code": "print('hello')", "language": "python"},
    )
    assert redacted["code"] == "print('hello')"


def test_nested_sensitive_keys_are_redacted():
    redacted = redact_tool_input(
        "unknown_tool",
        {"auth": {"token": "abc", "user": "demo"}, "note": "ok"},
    )
    assert redacted["auth"]["token"] == REDACTED
    assert redacted["auth"]["user"] == "demo"
    assert redacted["note"] == "ok"


# ---------------------------------------------------------------------------
# 值形态脱敏（2026-12-08 补）：键名正常但值是证件号/卡号/手机号
# ---------------------------------------------------------------------------


def test_id_card_in_normal_key_value_is_redacted():
    """「把身份证号记到台账」场景：ledger 的 value 参数键名不敏感，值敏感。

    只按键名脱敏时，身份证号会原样落进 tool_confirmation / 审计记录。
    """
    redacted = redact_tool_input(
        "ledger", {"action": "add", "note": "身份证 110101199003071234"}
    )
    assert "110101199003071234" not in redacted["note"]
    assert redacted["note"] == "身份证 [身份证号已隐藏]"


def test_bank_card_and_phone_in_values_are_redacted():
    redacted = redact_tool_input(
        "todo",
        {"title": "还款", "desc": "卡号 6222 0000 1111 2222，手机 13800138000"},
    )
    assert "6222 0000 1111 2222" not in redacted["desc"]
    assert "13800138000" not in redacted["desc"]


def test_sensitive_key_still_fully_masked_not_partially():
    """键名敏感的整个值仍替换为 ***（不能退化成只抹号码、留下其余字符）。"""
    redacted = redact_tool_input(
        "account_change_password",
        {"new_password": "Card 6222 0000 1111 2222"},
    )
    assert redacted["new_password"] == REDACTED


def test_original_input_is_not_mutated():
    original = {"note": "身份证 110101199003071234"}
    redact_tool_input("ledger", original)
    assert original["note"] == "身份证 110101199003071234"


def test_operation_target_is_visible_in_confirmation():
    """「操作目标」必须原样可见：换邮箱时确认卡要显示改成哪个邮箱。

    防呆要求：用户得能核对「我到底在改成哪个地址」。把 new_email 抹成
    [邮箱已隐藏] 会让用户只能盲确认。这里的豁免**只针对值形态脱敏**，
    同工具的 code / current_password 仍整体替换为 ***。
    """
    redacted = redact_tool_input(
        "account_change_email",
        {
            "op": "confirm",
            "new_email": "new@example.com",
            "code": "123456",
            "current_password": "old-pass",
        },
    )
    assert redacted["new_email"] == "new@example.com", "操作目标被误抹，用户无法核对"
    assert redacted["code"] == REDACTED
    assert redacted["current_password"] == REDACTED


def test_exemption_does_not_leak_secret_keys():
    """豁免表只放行指定键；同工具其它键即使命中敏感键规则也必须遮住。"""
    redacted = redact_tool_input(
        "account_change_email",
        {"new_email": "a@b.com", "code": "999999", "token": "abc123"},
    )
    assert redacted["new_email"] == "a@b.com"
    assert redacted["code"] == REDACTED
    assert redacted["token"] == REDACTED
