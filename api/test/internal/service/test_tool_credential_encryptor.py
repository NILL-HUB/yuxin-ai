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


def test_mask_value_keeps_edges_and_masks_middle():
    assert enc.mask_value("") == ""
    assert enc.mask_value("sk-real") == "*******"          # len<=8：整体掩码
    assert enc.mask_value("plain-value-123") == "plai*******-123"  # 保留首尾 4 位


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
    assert masked_plain["app_secret"] == "plai*******-123"
    assert masked_cipher["app_secret"] == masked_plain["app_secret"]
    assert masked_plain["folder_path"] == "/docs"


def test_mask_fields_keeps_non_secret_values():
    result = enc.mask_fields({"folder_path": "/docs", "api_key": "k-12345679"}, secret_keys=SECRETS)
    assert result["folder_path"] == "/docs"
    assert result["api_key"] == "k-12**5679"


def test_env_helpers_round_trip():
    encrypted = enc.encrypt_env({"API_KEY": "v1", "DEBUG": "true"})
    assert enc.decrypt_env(encrypted) == {"API_KEY": "v1", "DEBUG": "true"}
    masked = enc.mask_env(encrypted)
    assert masked["API_KEY"] == "**"
    assert masked["DEBUG"] == "****"
