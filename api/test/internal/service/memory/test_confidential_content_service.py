from internal.service.memory.confidential_content_service import (
    MASKED_PLACEHOLDER,
    ConfidentialContentService,
)
from internal.service.tool_credential_encryptor import is_encrypted


def test_non_secret_content_stays_plaintext():
    encoded = ConfidentialContentService.encode("用户喜欢吃苹果", "preference")
    assert encoded["encrypted"] is False
    assert encoded["content"] == "用户喜欢吃苹果"
    assert encoded["content_preview"] is None


def test_secret_memory_type_encrypts_and_previews():
    raw = "我的邮箱是 demo@example.com，密码是 abc12345"
    encoded = ConfidentialContentService.encode(raw, "secret")
    assert encoded["encrypted"] is True
    assert is_encrypted(encoded["content"])
    assert raw not in encoded["content"]
    assert "demo@example.com" not in encoded["content_preview"]
    assert ConfidentialContentService.decode(encoded["content"]) == raw


def test_confidential_text_is_encrypted_even_with_normal_type():
    raw = "我的手机号是 13800138000"
    encoded = ConfidentialContentService.encode(raw, "preference")
    assert encoded["encrypted"] is True
    assert is_encrypted(encoded["content"])
    assert "13800138000" not in encoded["content_preview"]


def test_sanitize_record_never_returns_ciphertext():
    encoded = ConfidentialContentService.encode("密码是 abc12345", "secret")
    record = {
        "content": encoded["content"],
        "content_preview": encoded["content_preview"],
        "summary": encoded["content"],
        "content_encrypted": "should-be-removed",
    }
    sanitized = ConfidentialContentService.sanitize_record(record)
    assert sanitized["content"] == encoded["content_preview"]
    assert sanitized["summary"] == encoded["content_preview"]
    assert "content_encrypted" not in sanitized
    assert is_encrypted(sanitized["content"]) is False


def test_decode_is_safe_for_plaintext_and_empty():
    assert ConfidentialContentService.decode("普通文本") == "普通文本"
    assert ConfidentialContentService.decode("") == ""
    assert ConfidentialContentService.decode(None) == ""


def test_placeholder_is_non_empty():
    assert MASKED_PLACEHOLDER
