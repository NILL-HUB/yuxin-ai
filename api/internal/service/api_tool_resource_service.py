"""API 工具 ↔ 模型池资源池同步与凭证解析（api_tool 资源类型的唯一入口）。

- 资源定义：`resource_pool_config(model_type='api_tool')`，`resource_config` 存 OpenAPI schema
  与**普通请求头**（`secret=false`，明文，如 Content-Type/Accept）；
- 凭证：`model_key_config`，多字段存 `credentials_encrypted`（认证头名 → 密文）；
- 运行时：`resolve_header_map(provider)` 返回明文请求头（普通头 + 认证头）；
  `resource_id` 为空（迁移期旧数据）回退旧 `api_tool_provider.headers` 解密。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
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


def _plain_headers_of(resource: ResourcePoolConfig | None) -> dict[str, str]:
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
        session.query(ResourcePoolConfig)
        .filter(
            ResourcePoolConfig.provider == provider_key,
            ResourcePoolConfig.model_type == "api_tool",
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
        resource = ResourcePoolConfig(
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


def resolve_credential(provider) -> tuple[list[dict[str, str]], str]:
    """运行时解析 API 工具请求头（明文）并返回命中的 KEY id。

    返回 `(headers, key_id)`：`key_id` 供调用方记录成功/失败（额度累计、熔断）。
    `resource_id` 为空时回退旧 headers 解密（迁移期，key_id 为空）。
    """
    resource_id = str(getattr(provider, "resource_id", "") or "").strip()
    if resource_id:
        session = _session()
        resource = (
            session.query(ResourcePoolConfig).filter(ResourcePoolConfig.id == resource_id).one_or_none()
        )
        # 复用 KEY 池的动态路由语义：只选 active、未生效前/未过期、额度未耗尽的 key，
        # 按 used_credits 升序轮换（与 RuntimeModelPoolService.select_key 同口径）。
        now = datetime.now(UTC).replace(tzinfo=None)
        candidates = (
            session.query(ModelKeyConfig)
            .filter(ModelKeyConfig.model_id == resource_id)
            .all()
        )
        eligible = []
        for candidate in candidates:
            if str(getattr(candidate, "status", "")) != "active":
                continue
            effective_at = getattr(candidate, "effective_at", None)
            if effective_at is not None and effective_at > now:
                continue
            expires_at = getattr(candidate, "expires_at", None)
            if expires_at is not None and expires_at <= now:
                continue
            quota = float(getattr(candidate, "tenant_quota", 0) or 0)
            used = float(getattr(candidate, "used_credits", 0) or 0)
            if quota > 0 and used >= quota:
                continue
            eligible.append(candidate)
        eligible.sort(
            key=lambda item: (
                float(getattr(item, "used_credits", 0) or 0),
                getattr(item, "created_at", None) or now,
            )
        )
        key = eligible[0] if eligible else None
        merged: dict[str, str] = {}
        merged.update(_plain_headers_of(resource))
        merged.update(_decrypt_key_credentials(key))
        if merged:
            return (
                [{"key": name, "value": value} for name, value in merged.items()],
                str(getattr(key, "id", "") or ""),
            )
    return (
        [
            {"key": str(item.get("key")), "value": str(item.get("value"))}
            for item in decrypt_headers(getattr(provider, "headers", None))
            if isinstance(item, dict) and item.get("key")
        ],
        "",
    )


def resolve_header_map(provider) -> list[dict[str, str]]:
    """兼容入口：只返回明文请求头。"""
    return resolve_credential(provider)[0]


def ensure_api_tool_resources() -> int:
    """启动幂等补齐：把尚未绑定资源池的 API 工具迁移到「资源池行 + KEY 行」。

    旧数据（`resource_id` 为空）从 `api_tool_provider.headers` 解密后写入资源池；
    已绑定的跳过，避免每次启动覆盖管理员后改的凭证。返回本次迁移条数。
    """
    from internal.model.api_tool import ApiToolProvider

    session = _session()
    migrated = 0
    try:
        providers = session.query(ApiToolProvider).all()
    except Exception:
        logger.warning("读取 API 工具 provider 失败，跳过资源池补齐", exc_info=True)
        return 0

    for provider in providers:
        if str(getattr(provider, "resource_id", "") or "").strip():
            continue
        try:
            plain_headers = (
                decrypt_headers(provider.headers) if provider.headers else []
            )
        except Exception:
            logger.warning(
                "API 工具旧 headers 解密失败 provider=%s", provider.id, exc_info=True
            )
            plain_headers = []
        try:
            resource_id = sync_provider_resource(
                provider=provider,
                plain_headers=plain_headers,
                openapi_schema=provider.openapi_schema or "",
            )
            provider.resource_id = resource_id
            migrated += 1
        except Exception:
            logger.warning(
                "API 工具迁移资源池失败 provider=%s", provider.id, exc_info=True
            )
    if migrated:
        session.commit()
        logger.info("API 工具资源池补齐完成 %d 条", migrated)
    orphan_removed = cleanup_orphan_api_tool_resources()
    if orphan_removed:
        logger.info("清理孤儿 API 工具资源 %d 条", orphan_removed)
    return migrated


def delete_provider_resource(provider) -> None:
    """删除 API 工具时清理资源池行与 KEY 行，避免删除后留下孤儿凭证。"""
    resource_id = str(getattr(provider, "resource_id", "") or "").strip()
    if not resource_id:
        return
    session = _session()
    try:
        session.query(ModelKeyConfig).filter(ModelKeyConfig.model_id == resource_id).delete()
        session.query(ResourcePoolConfig).filter(ResourcePoolConfig.id == resource_id).delete()
        session.commit()
    except Exception:
        session.rollback()
        logger.warning(
            "清理 API 工具资源池失败 provider=%s",
            getattr(provider, "id", ""),
            exc_info=True,
        )


def cleanup_orphan_api_tool_resources() -> int:
    """清理没有对应 api_tool_provider 的资源池行与 KEY（历史删除遗留）。"""
    from internal.model.api_tool import ApiToolProvider

    session = _session()
    try:
        resources = (
            session.query(ResourcePoolConfig)
            .filter(ResourcePoolConfig.model_type == "api_tool")
            .all()
        )
    except Exception:
        return 0

    removed = 0
    for resource in resources:
        provider_id = str(resource.provider or "").replace("api_tool:", "").strip()
        if provider_id:
            exists = (
                session.query(ApiToolProvider.id)
                .filter(ApiToolProvider.id == provider_id)
                .first()
            )
            if exists:
                continue
        session.query(ModelKeyConfig).filter(
            ModelKeyConfig.model_id == str(resource.id)
        ).delete()
        session.delete(resource)
        removed += 1
    if removed:
        session.commit()
    return removed
