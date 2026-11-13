"""凭证加密模块测试：值级原语与字段级（secret_keys 白名单）统一操作。

覆盖 `encrypt_fields` / `decrypt_fields` / `mask_fields` 的语义边界：
幂等加密、明文兼容（不误清空）、解密失败降级、strict 模式抛错、掩码不区分明文/密文。
"""
import pytest

from internal.service import tool_credential_encryptor as enc

SECRETS = frozenset({"app_secret", "api_key"})


def test_value_primitives_round_trip():
    token = enc.encrypt_value("sk-real")
    assert token.startswith("gAAAAA")
    assert enc.decrypt_value(token) == "sk-real"
    assert enc.is_encrypted(token) is True
    assert enc.is_encrypted("plain") is False


def test_mask_value_uses_fixed_sentinel_without_leaking_length():
    assert enc.mask_value("") == ""
    assert enc.mask_value("sk-real") == enc.MASK_SENTINEL
    assert enc.mask_value("plain-value-123") == enc.MASK_SENTINEL
    # 超长密钥（如 1703 字符的应用私钥）掩码长度仍固定，不泄露原文长度
    long_key = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ" * 48
    assert len(long_key) > 1600
    masked = enc.mask_value(long_key)
    assert masked == enc.MASK_SENTINEL
    assert len(masked) == 6
    assert enc.mask_value("a") == enc.mask_value("a" * 4096)


def test_is_masked_value_recognizes_only_the_fixed_sentinel():
    assert enc.is_masked_value(enc.MASK_SENTINEL) is True
    assert enc.is_masked_value(f"  {enc.MASK_SENTINEL}  ") is True
    assert enc.is_masked_value("") is False
    assert enc.is_masked_value("sk-real") is False
    # 历史按长度生成的掩码不再是当前哨兵（离线开发不保留旧数据兼容分支）
    assert enc.is_masked_value("plai*******-123") is False
    assert enc.is_masked_value(None) is False


def test_encrypt_fields_only_touches_secret_keys():
    result = enc.encrypt_fields(
        {"app_secret": "s1", "folder_path": "/docs", "api_key": "", "count": 3},
        secret_keys=SECRETS,
    )
    assert enc.is_encrypted(result["app_secret"]) is True
    assert result["folder_path"] == "/docs"
    assert result["api_key"] == ""
    assert result["count"] == 3


def test_encrypt_fields_is_idempotent():
    once = enc.encrypt_fields({"app_secret": "s1"}, secret_keys=SECRETS)
    twice = enc.encrypt_fields(once, secret_keys=SECRETS)
    assert twice["app_secret"] == once["app_secret"]
    assert enc.decrypt_value(twice["app_secret"]) == "s1"


def test_decrypt_fields_lenient_keeps_plaintext_and_degrades_on_failure():
    """strict=False：明文原样保留（兼容历史明文），解密失败降级空串。"""
    result = enc.decrypt_fields(
        {"app_secret": "legacy-plain", "api_key": "gAAAAA-not-a-valid-token", "folder_path": "/x"},
        secret_keys=SECRETS,
    )
    assert result["app_secret"] == "legacy-plain"
    assert result["api_key"] == ""
    assert result["folder_path"] == "/x"


def test_decrypt_fields_strict_raises_on_invalid_ciphertext():
    with pytest.raises(ValueError):
        enc.decrypt_fields({"api_key": "gAAAAA-not-a-valid-token"}, secret_keys=SECRETS, strict=True)


def test_decrypt_fields_round_trip():
    encrypted = enc.encrypt_fields({"app_secret": "s1"}, secret_keys=SECRETS)
    assert enc.decrypt_fields(encrypted, secret_keys=SECRETS)["app_secret"] == "s1"


def test_mask_fields_masks_both_plaintext_and_ciphertext_identically():
    plain = {"app_secret": "plain-value-123", "folder_path": "/docs"}
    encrypted = enc.encrypt_fields(plain, secret_keys=SECRETS)
    masked_plain = enc.mask_fields(plain, secret_keys=SECRETS)
    masked_cipher = enc.mask_fields(encrypted, secret_keys=SECRETS)
    assert masked_plain["app_secret"] == enc.MASK_SENTINEL
    assert masked_cipher["app_secret"] == masked_plain["app_secret"]
    assert masked_plain["folder_path"] == "/docs"


def test_mask_fields_keeps_non_secret_values():
    result = enc.mask_fields({"folder_path": "/docs", "api_key": "k-12345679"}, secret_keys=SECRETS)
    assert result["folder_path"] == "/docs"
    assert result["api_key"] == enc.MASK_SENTINEL


def test_env_helpers_round_trip():
    encrypted = enc.encrypt_env({"API_KEY": "v1", "DEBUG": "true"})
    assert enc.decrypt_env(encrypted) == {"API_KEY": "v1", "DEBUG": "true"}
    masked = enc.mask_env(encrypted)
    assert masked["API_KEY"] == enc.MASK_SENTINEL
    assert masked["DEBUG"] == enc.MASK_SENTINEL
