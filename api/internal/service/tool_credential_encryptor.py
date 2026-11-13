"""凭证加密服务（Fernet AES-256）—— 全仓凭证加解密/脱敏的**单一权威入口**。

覆盖三类存储形态（业务表各自保留凭证列，本模块统一提供值级与字典级能力）：
- 扁平 value：`encrypt_value` / `decrypt_value` / `mask_value`（如 bridge_token_encrypted、
  model_key_config.key_value_encrypted 这类专用列）；
- env 字典：`encrypt_env` / `decrypt_env` / `mask_env`（如 builtin_tool_provider.credentials、
  sandbox_config.credentials、mcp env）；
- 字段白名单字典：`encrypt_fields` / `decrypt_fields` / `mask_fields`（如 payment configs、
  external_data_source config：仅对声明的敏感 key 处理，其余原样）；
- headers 列表：`encrypt_headers` / `decrypt_headers` / `mask_headers`。

设计要点：
- 复用 MODEL_KEY_ENCRYPTION_KEY 环境变量（避免引入新密钥）
- 若未配置则生成临时内存密钥并 WARNING（与 admin_model_pool_service 保持一致）
- 加密粒度：对 value 子字段加密，保留 key 字段可读
- 列表/详情 API 调用 xx_mask_* 脱敏显示；运行时调用 xx_decrypt_* 还原真实值
- 「是否已配置」的唯一判定实现为 `is_placeholder_secret`（占位符/空值均视为未配置）
"""
from __future__ import annotations

import logging
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)


def _is_placeholder_key(raw_key: str) -> bool:
    """判断 Fernet 密钥是否未配置或为占位符。"""
    if not raw_key:
        return True
    lowered = raw_key.lower()
    return (
        lowered.startswith("your-")
        or "-here" in lowered
        or raw_key.startswith("<changeme")
        or raw_key.startswith("placeholder-")
    )


# 凭证**值**的占位符标记：`.env.example` 默认值（your-xxx-key-here 等）不是真实凭证
_PLACEHOLDER_VALUE_MARKERS = (
    "your-",
    "your_",
    "-here",
    "changeme",
    "placeholder",
    "example-",
    "<changeme",
)


def is_placeholder_secret(value: str | None) -> bool:
    """判断凭证**值**是否为空或占位符（视为「未配置」）。

    与 `_is_placeholder_key`（判断 Fernet 加密密钥）区分：本函数用于判断业务凭证值。
    全仓唯一的占位符判定实现，供内置工具凭证、沙箱凭证、工具凭证解析器共用。
    """
    text = str(value or "").strip().lower()
    if not text:
        return True
    return any(marker in text for marker in _PLACEHOLDER_VALUE_MARKERS)


def load_fernet_from_env(env_name: str, component_name: str) -> Fernet:
    """加载 Fernet 密钥（供各凭证加密模块共享）。

    规则：
    - 密钥未配置或为占位符时：
      - 生产环境（APP_ENV=production）直接抛错，阻止服务以弱/临时密钥启动（M-2）；
      - 开发/测试环境生成临时内存密钥并 WARNING（保留重启后需重新加密的行为）。
    - 非法密钥格式一律抛 ValueError。
    """
    raw_key = os.getenv(env_name, "").strip()
    if _is_placeholder_key(raw_key):
        is_production = str(os.getenv("APP_ENV") or "").strip().lower() == "production"
        if is_production:
            raise RuntimeError(
                f"{env_name} 未配置（或为占位符），生产环境禁止使用临时/占位密钥加密凭证。"
                "请配置有效 Fernet 密钥（生成方法: python -c "
                '"from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"）后重启服务。'
            )
        raw_key = Fernet.generate_key().decode("utf-8")
        logger.warning(
            "%s: %s 未配置，已生成临时内存密钥，"
            "重启后将无法解密历史凭证，请尽快配置该环境变量",
            component_name,
            env_name,
        )
    try:
        return Fernet(raw_key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise ValueError(
            f"{env_name} 不是合法的 Fernet 密钥，请使用 Fernet.generate_key() 生成"
        ) from exc


def _load_fernet() -> Fernet:
    """加载 Fernet 密钥，优先复用 MODEL_KEY_ENCRYPTION_KEY，避免引入新密钥。"""
    return load_fernet_from_env("MODEL_KEY_ENCRYPTION_KEY", "工具凭证")


_FERNET = _load_fernet()


# 加密后字段在 JSONB 中的标记前缀，用于区分已加密和未加密的值
# 采用 Fernet token 的特征前缀 "gAAAAA" 作为隐式标记（Fernet token 始终以此开头）
_ENCRYPTED_PREFIX = "gAAAAA"


def is_encrypted(value: str | None) -> bool:
    """判断 value 是否已加密。"""
    return bool(value) and isinstance(value, str) and value.startswith(_ENCRYPTED_PREFIX)


def encrypt_value(value: str) -> str:
    """加密单个字符串值，返回 Fernet token 字符串。"""
    if not value:
        return ""
    return _FERNET.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_value(token: str) -> str:
    """解密 Fernet token 字符串，失败抛 ValueError（让调用方感知密钥/数据问题）。"""
    if not token:
        return ""
    try:
        return _FERNET.decrypt(token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise ValueError("凭证解密失败，可能密钥已变更或数据未迁移") from exc


# 脱敏哨兵：所有凭证/密钥的展示掩码**固定**为该值。
# 固定形态的理由：
# 1. 按原文长度生成 `*` 会把密钥长度泄露给查看者；
# 2. 超长密钥（如 1703 字符的应用私钥）会把管理页撑高到整屏不可用；
# 3. 统一哨兵让「保存时区分掩码与真实值」只有一个判定标准（`is_masked_value`）。
MASK_SENTINEL = "******"


def mask_value(value: str) -> str:
    """脱敏显示：非空值一律返回固定哨兵，不暴露原文长度/首尾字符。

    空值仍返回空串（前端据此区分「未配置」与「已配置」）。
    """
    if not value:
        return ""
    return MASK_SENTINEL


def is_masked_value(value: object) -> bool:
    """判断值是否为脱敏哨兵（保存路径不得把掩码当真实凭证加密入库）。"""
    return isinstance(value, str) and value.strip() == MASK_SENTINEL


def encrypt_headers(headers: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """加密 headers 列表中的 value 字段（幂等：已加密的 value 跳过并记 warning）。

    输入格式：[{"key": "Authorization", "value": "Bearer xxx"}]
    输出格式：[{"key": "Authorization", "value": "<encrypted>"}]
    """
    if not headers or not isinstance(headers, list):
        return []
    result = []
    for item in headers:
        if not isinstance(item, dict):
            continue
        new_item = dict(item)
        value = new_item.get("value")
        # secret=False 表示普通请求头（Content-Type/Accept 等），明文存储不加密
        if new_item.get("secret") is False:
            result.append(new_item)
            continue
        if isinstance(value, str) and value:
            if value.startswith(_ENCRYPTED_PREFIX):
                logger.warning("encrypt_headers 收到已加密的 value，已跳过；请确认数据来源是否正确")
            else:
                new_item["value"] = encrypt_value(value)
        result.append(new_item)
    return result


def decrypt_headers(headers: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """解密 headers 列表中的 value 字段（返回真实值，用于运行时调用）。

    所有非空 value 都尝试解密；若 value 不是合法密文（InvalidToken），抛 ValueError。
    """
    if not headers or not isinstance(headers, list):
        return []
    result = []
    for item in headers:
        if not isinstance(item, dict):
            continue
        new_item = dict(item)
        if new_item.get("secret") is False:
            result.append(new_item)
            continue
        value = new_item.get("value")
        if isinstance(value, str) and value:
            new_item["value"] = decrypt_value(value)
        result.append(new_item)
    return result


def mask_headers(headers: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """脱敏 headers 列表（用于 admin 列表/详情 API 展示）。

    所有非空 value 都先解密再脱敏；若解密失败抛 ValueError。
    """
    if not headers or not isinstance(headers, list):
        return []
    result = []
    for item in headers:
        if not isinstance(item, dict):
            continue
        new_item = dict(item)
        if new_item.get("secret") is False:
            result.append(new_item)
            continue
        value = new_item.get("value")
        if isinstance(value, str) and value:
            real_value = decrypt_value(value)
            new_item["value"] = mask_value(real_value)
        result.append(new_item)
    return result


def encrypt_env(env: dict[str, Any] | None) -> dict[str, Any]:
    """加密 env 字典中的所有 value（幂等：已加密的 value 跳过并记 warning）。

    输入格式：{"API_KEY": "sk-xxx", "DEBUG": "true"}
    输出格式：{"API_KEY": "<encrypted>", "DEBUG": "<encrypted>"}
    """
    if not env or not isinstance(env, dict):
        return {}
    result = {}
    for key, value in env.items():
        if isinstance(value, str) and value:
            if value.startswith(_ENCRYPTED_PREFIX):
                logger.warning("encrypt_env 收到已加密的 value，已跳过；请确认数据来源是否正确")
                result[key] = value
            else:
                result[key] = encrypt_value(value)
        else:
            result[key] = value
    return result


def decrypt_env(env: dict[str, Any] | None) -> dict[str, Any]:
    """解密 env 字典（返回真实值，用于运行时子进程 env 注入）。

    所有非空 value 都尝试解密；若 value 不是合法密文（InvalidToken），抛 ValueError。
    """
    if not env or not isinstance(env, dict):
        return {}
    result = {}
    for key, value in env.items():
        if isinstance(value, str) and value:
            result[key] = decrypt_value(value)
        else:
            result[key] = value
    return result


def mask_env(env: dict[str, Any] | None) -> dict[str, Any]:
    """脱敏 env 字典（用于 admin 展示）。

    所有非空 value 都先解密再脱敏；若解密失败抛 ValueError。
    """
    if not env or not isinstance(env, dict):
        return {}
    result = {}
    for key, value in env.items():
        if isinstance(value, str) and value:
            real_value = decrypt_value(value)
            result[key] = mask_value(real_value)
        else:
            result[key] = value
    return result


def encrypt_fields(
    values: dict[str, Any] | None,
    *,
    secret_keys: frozenset[str] | set[str],
) -> dict[str, Any]:
    """加密**指定敏感 key 集**的值（幂等：已加密的值跳过）；其余 key 原样保留。

    用于「同一字典里少数 key 是敏感字段」的存储形态（payment configs、
    external_data_source config 等），避免各 service 手写加密循环。
    """
    if not values or not isinstance(values, dict):
        return {}
    result: dict[str, Any] = {}
    for key, value in values.items():
        if key in secret_keys and isinstance(value, str) and value:
            result[key] = value if is_encrypted(value) else encrypt_value(value)
        else:
            result[key] = value
    return result


def decrypt_fields(
    values: dict[str, Any] | None,
    *,
    secret_keys: frozenset[str] | set[str],
    strict: bool = False,
) -> dict[str, Any]:
    """解密**指定敏感 key 集**；其余 key 原样保留。

    - strict=False（默认，运行时读取）：仅解密「已加密」的值；未加密的（历史明文或迁移未覆盖）
      原样保留，解密失败的降级为空串并告警 —— 不把仍在使用的明文误清空，也不把密文当明文外发；
    - strict=True（网关调用前等要求凭证可用的场景）：所有非空值都必须解密成功，失败抛 ValueError。
    """
    if not values or not isinstance(values, dict):
        return {}
    result: dict[str, Any] = {}
    for key, value in values.items():
        if key not in secret_keys or not isinstance(value, str) or not value:
            result[key] = value
            continue
        if strict:
            result[key] = decrypt_value(value)
            continue
        if not is_encrypted(value):
            result[key] = value
            continue
        try:
            result[key] = decrypt_value(value)
        except ValueError:
            logger.warning("凭证字段解密失败 key=%s，已降级为空串", key)
            result[key] = ""
    return result


def mask_fields(
    values: dict[str, Any] | None,
    *,
    secret_keys: frozenset[str] | set[str],
) -> dict[str, Any]:
    """对**指定敏感 key 集**输出掩码（明文/密文均可处理）；其余 key 原样保留。

    用于 admin 列表/详情展示，不区分存量明文与密文，一律脱敏。
    """
    if not values or not isinstance(values, dict):
        return {}
    result: dict[str, Any] = {}
    for key, value in values.items():
        if key in secret_keys and isinstance(value, str) and value:
            real = value
            if is_encrypted(value):
                try:
                    real = decrypt_value(value)
                except ValueError:
                    real = ""
            result[key] = mask_value(real)
        else:
            result[key] = value
    return result
