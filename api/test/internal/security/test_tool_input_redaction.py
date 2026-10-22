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
