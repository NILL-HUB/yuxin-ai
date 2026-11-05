"""API 工具 ↔ 模型池资源池同步与凭证解析（api_tool 资源类型的唯一入口）。

- 资源定义：`model_pool_config(model_type='api_tool')`，`resource_config` 存 OpenAPI schema
  与**普通请求头**（`secret=false`，明文，如 Content-Type/Accept）；
- 凭证：`model_key_config`，多字段存 `credentials_encrypted`（认证头名 → 密文）；
- 运行时：`resolve_header_map(provider)` 返回明文请求头（普通头 + 认证头）；
  `resource_id` 为空（迁移期旧数据）回退旧 `api_tool_provider.headers` 解密。
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from internal.model.model_pool_entity import ModelKeyConfig, ModelPoolConfig
from internal.service.tool_credential_encryptor import decrypt_headers, encrypt_value

logger = logging.getLogger(__name__)


def _session():
    from internal.extension.database_extension import db

    return db.session


def _resource_provider_key(provider_id: Any) -> str:
    return f"api_tool:{provider_id}"


def _decrypt_key_credentials(key: ModelKeyConfig | None) -> dict[str, str]:
    if key is None:
        return {}
    from internal.service.admin_model_pool_service import decrypt_key_value

    encrypted = key.credentials_encrypted or {}
    if not isinstance(encrypted, dict):
        return {}
    result: dict[str, str] = {}
    for name, value in encrypted.items():
        try:
            result[str(name)] = decrypt_key_value(str(value))
        except Exception:
            logger.warning("API 工具凭证字段解密失败 name=%s", name, exc_info=True)
    return result


def _plain_headers_of(resource: ModelPoolConfig | None) -> dict[str, str]:
    config = (resource.resource_config or {}) if resource is not None else {}
    items = config.get("plain_headers") if isinstance(config, dict) else None
    result: dict[str, str] = {}
    for item in items or []:
        if isinstance(item, dict) and item.get("key"):
            result[str(item["key"])] = str(item.get("value") or "")
    return result


def sync_provider_resource(
    *,
    provider,
    plain_headers: list[dict] | None,
    openapi_schema: str = "",
) -> str:
    """创建/更新 API 工具的资源池行与 KEY 行，返回 resource_id。

    入参 headers 约定：`secret=false` 为普通请求头（明文进 resource_config）；
    其余为认证头（进 KEY 池）。认证头值为掩码（****）或空时沿用 KEY 池原值。
    """
    session = _session()
    provider_key = _resource_provider_key(provider.id)
    account_id = getattr(provider, "account_id", None)
    scope = "account" if account_id else "platform"

    resource = (
        session.query(ModelPoolConfig)
        .filter(
            ModelPoolConfig.provider == provider_key,
            ModelPoolConfig.model_type == "api_tool",
        )
        .one_or_none()
    )
    existing_plain_headers = _plain_headers_of(resource)

    key = None
    if resource is not None:
        key = (
            session.query(ModelKeyConfig)
            .filter(ModelKeyConfig.model_id == str(resource.id))
            .order_by(ModelKeyConfig.created_at.asc())
            .first()
        )
    existing_credentials = _decrypt_key_credentials(key)

    credentials: dict[str, str] = {}
    schema: list[dict] = []
    plain_items: list[dict] = []
    for item in plain_headers or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("key") or "").strip()
        if not name:
            continue
        value = str(item.get("value") or "")
        if item.get("secret") is False:
            # 普通头：明文进资源定义；空值沿用旧值
            plain_items.append(
                {"key": name, "value": value or existing_plain_headers.get(name, "")}
            )
            continue
        if not value or "****" in value:
            original = existing_credentials.get(name)
            if original:
                credentials[name] = encrypt_value(original)
                schema.append({"name": name, "secret": True})
            continue
        credentials[name] = encrypt_value(value)
        schema.append({"name": name, "secret": True})

    if resource is None:
        resource = ModelPoolConfig(
            id=uuid4(),
            provider=provider_key,
            model_name=str(getattr(provider, "name", "") or "api_tool"),
            model_type="api_tool",
            scope=scope,
            account_id=account_id,
            resource_config={"openapi_schema": openapi_schema, "plain_headers": plain_items},
            status="active",
            pricing_mode="per_call",
        )
        session.add(resource)
        session.flush()
    else:
        resource.model_name = str(getattr(provider, "name", "") or resource.model_name)
        resource.scope = scope
        resource.account_id = account_id
        resource.resource_config = {
            **(resource.resource_config or {}),
            "openapi_schema": openapi_schema,
            "plain_headers": plain_items,
        }

    if key is None:
        key = ModelKeyConfig(
            id=uuid4(),
            provider=provider_key,
            key_alias=str(getattr(provider, "name", "") or "api_tool"),
            key_value_encrypted="",
            resource_kind="api_tool",
            credential_schema=schema,
            credentials_encrypted=credentials,
            model_id=str(resource.id),
            status="active",
        )
        session.add(key)
    else:
        key.key_alias = str(getattr(provider, "name", "") or key.key_alias)
        key.resource_kind = "api_tool"
        key.credential_schema = schema
        if credentials:
            key.credentials_encrypted = credentials
        key.status = "active"
    session.commit()
    return str(resource.id)


def resolve_header_map(provider) -> list[dict[str, str]]:
    """运行时解析 API 工具请求头（明文）：KEY 池认证头 + resource_config 普通头。

    `resource_id` 为空时回退旧 headers 解密（迁移期）。
    """
    resource_id = str(getattr(provider, "resource_id", "") or "").strip()
    if resource_id:
        session = _session()
        resource = (
            session.query(ModelPoolConfig).filter(ModelPoolConfig.id == resource_id).one_or_none()
        )
        key = (
            session.query(ModelKeyConfig)
            .filter(ModelKeyConfig.model_id == resource_id)
            .order_by(ModelKeyConfig.used_credits.asc(), ModelKeyConfig.created_at.asc())
            .first()
        )
        merged: dict[str, str] = {}
        merged.update(_plain_headers_of(resource))
        merged.update(_decrypt_key_credentials(key))
        if merged:
            return [{"key": name, "value": value} for name, value in merged.items()]
    return [
        {"key": str(item.get("key")), "value": str(item.get("value"))}
        for item in decrypt_headers(getattr(provider, "headers", None))
        if isinstance(item, dict) and item.get("key")
    ]
