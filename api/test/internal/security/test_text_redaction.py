"""自由文本脱敏：邮箱/密码/手机号/API Key 不得进入持久化记忆与标题。"""

from internal.security.text_redaction import (
    redact_payload,
    redact_sensitive_text,
)


def test_email_is_fully_redacted():
    text = "账号 nill.accept@example.com 的余额"
    assert redact_sensitive_text(text) == "账号 [邮箱已隐藏] 的余额"


def test_password_with_secret_value_is_redacted():
    text = "账号 a@b.com，密码 yuanyu1015，帮我登录"
    redacted = redact_sensitive_text(text)
    assert "yuanyu1015" not in redacted
    assert "密码 [已隐藏]" in redacted or "密码[已隐藏]" in redacted


def test_normal_sentence_about_password_is_not_mangled():
    text = "密码可在账号设置里修改"
    assert redact_sensitive_text(text) == text


def test_phone_and_api_key_are_redacted():
    text = "手机 13812345678，key sk-abcdefgh12345678"
    redacted = redact_sensitive_text(text)
    assert "13812345678" not in redacted
    assert "sk-abcdefgh12345678" not in redacted
    assert "[手机号已隐藏]" in redacted
    assert "[密钥已隐藏]" in redacted


def test_payload_recursion_redacts_nested_values():
    payload = {
        "query": "账号 a@b.com，密码 Test123456",
        "items": ["手机 13812345678", {"nested": "user@example.com"}],
        "count": 3,
    }
    redacted = redact_payload(payload)
    assert "a@b.com" not in str(redacted)
    assert "Test123456" not in str(redacted)
    assert "13812345678" not in str(redacted)
    assert "user@example.com" not in str(redacted)
    assert redacted["count"] == 3
