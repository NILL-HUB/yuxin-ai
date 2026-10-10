"""外部数据源凭证处理：对 config 中的敏感 key 做 Fernet 加密/解密/脱敏。

复用 tool_credential_encryptor 的字段级统一能力（MODEL_KEY_ENCRYPTION_KEY），
仅处理约定敏感 key；非敏感配置（folder_path/owner/repo/database_id 等）
保持明文，保证可读与可查询。
"""
from __future__ import annotations

from typing import Any

from internal.service.tool_credential_encryptor import (
    decrypt_fields,
    encrypt_fields,
    mask_fields,
)

# 需要加密存储的 config key（覆盖 lark/notion/github 的全部凭证字段）
SENSITIVE_KEYS = frozenset(
    {
        "app_secret",
        "integration_token",
        "personal_access_token",
        "api_key",
        "token",
        "client_secret",
    }
)


def encrypt_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """加密敏感 key 的值（幂等：已加密值跳过）。"""
    return encrypt_fields(config, secret_keys=SENSITIVE_KEYS)


def decrypt_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """解密敏感 key，供连接器调用外部 API。

    仅解密「已加密」的值；未加密（历史明文或迁移未覆盖）的值原样返回，
    解密失败的降级为空串并告警（不把密文当明文外发、也不误清空明文）。
    """
    return decrypt_fields(config, secret_keys=SENSITIVE_KEYS)


def mask_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """脱敏输出：敏感 key 一律返回掩码（不区分明文/密文），用于 API 返回。"""
    return mask_fields(config, secret_keys=SENSITIVE_KEYS)
