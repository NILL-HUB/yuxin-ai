"""外部工具目录同步（当前接入官方 MCP Registry）。

定位：**只同步元数据**。不下载代码、不连接第三方服务、不保存任何凭证。
「安装」是审批通过后的独立动作（`ToolAcquisitionService.apply`）。

官方 Registry 的 Aggregators 指南明确鼓励下游 marketplace 消费（建议低频拉取），
因此本服务是「索引」而不是「镜像执行」。Glama 等明确禁止批量转载的源不接入。

API：``GET https://registry.modelcontextprotocol.io/v0/servers?limit=100&cursor=...``
匿名可用；返回版本记录，``_meta.isLatest`` 标记最新版本。
"""

import logging
from datetime import UTC, datetime
from typing import Any

import requests
from sqlalchemy import func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from internal.extension.database_extension import db
from internal.lib.helper import escape_like_pattern
from internal.model import ToolCatalogSourceState, ToolSourceCatalog

logger = logging.getLogger(__name__)

MCP_REGISTRY_SOURCE = "mcp_registry"
MCP_REGISTRY_BASE_URL = "https://registry.modelcontextprotocol.io/v0/servers"
DEFAULT_PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 200
REQUEST_TIMEOUT_SECONDS = 30


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolCatalogService:
    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------ 同步

    def sync_mcp_registry(
        self,
        *,
        max_pages: int = DEFAULT_MAX_PAGES,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        """增量全量拉取官方 Registry 的最新版本条目（幂等 upsert）。"""
        cursor = ""
        pages = 0
        upserted = 0
        skipped = 0
        error = ""
        try:
            while pages < max_pages:
                params: dict[str, Any] = {"limit": page_size, "version": "latest"}
                if cursor:
                    params["cursor"] = cursor
                response = requests.get(
                    MCP_REGISTRY_BASE_URL,
                    params=params,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
                if response.status_code != 200:
                    error = f"HTTP {response.status_code}: {response.text[:300]}"
                    break
                payload = response.json() or {}
                servers = payload.get("servers") or []
                for item in servers:
                    if self._upsert_server(item):
                        upserted += 1
                    else:
                        skipped += 1
                meta = payload.get("metadata") or {}
                cursor = str(meta.get("nextCursor") or "")
                pages += 1
                if not cursor or not servers:
                    break
            self._save_state(
                source=MCP_REGISTRY_SOURCE,
                cursor=cursor,
                error=error,
                item_count=upserted,
            )
            logger.info(
                "工具目录同步完成 source=%s pages=%s upserted=%s skipped=%s error=%s",
                MCP_REGISTRY_SOURCE,
                pages,
                upserted,
                skipped,
                error,
            )
            return {
                "source": MCP_REGISTRY_SOURCE,
                "pages": pages,
                "upserted": upserted,
                "skipped": skipped,
                "error": error,
            }
        except Exception as exc:
            logger.exception("工具目录同步失败")
            self._save_state(
                source=MCP_REGISTRY_SOURCE,
                cursor=cursor,
                error=str(exc)[:2000],
                item_count=upserted,
            )
            return {
                "source": MCP_REGISTRY_SOURCE,
                "pages": pages,
                "upserted": upserted,
                "skipped": skipped,
                "error": str(exc),
            }

    def _upsert_server(self, item: dict[str, Any]) -> bool:
        server = (item or {}).get("server") or {}
        external_id = str(server.get("name") or "").strip()
        if not external_id:
            return False
        meta = (item or {}).get("_meta") or {}
        official_meta = meta.get("io.modelcontextprotocol.registry/official") or {}
        if official_meta.get("isLatest") is False:
            return False
        if str(official_meta.get("status") or "active") != "active":
            return False

        remotes = server.get("remotes") if isinstance(server.get("remotes"), list) else []
        packages = server.get("packages") if isinstance(server.get("packages"), list) else []
        repository = server.get("repository") if isinstance(server.get("repository"), dict) else {}
        transport_kind = "remote" if remotes else ("package" if packages else "")
        values = {
            "source": MCP_REGISTRY_SOURCE,
            "external_id": external_id,
            "name": external_id,
            "title": str(server.get("title") or "")[:256],
            "description": str(server.get("description") or ""),
            "transport_kind": transport_kind,
            "transport_spec": {"remotes": remotes, "packages": packages},
            "repository_url": str(repository.get("url") or "")[:512],
            "version": str(server.get("version") or "")[:64],
            "is_latest": bool(official_meta.get("isLatest", True)),
            # 命名空间归属验证 ≠ 安全审计：这里保持 False，避免把「能发版」误读成「可信」
            "publisher_verified": False,
            "publisher_name": external_id.split("/")[0][:256] if "/" in external_id else "",
            "risk_hints": self._build_risk_hints(remotes, packages),
            "license_note": "",
            "last_seen_at": _utcnow_naive(),
            "fetched_at": _utcnow_naive(),
        }
        statement = pg_insert(ToolSourceCatalog).values(**values)
        statement = statement.on_conflict_do_update(
            constraint="uq_tool_source_catalog_source_external",
            set_={
                "name": statement.excluded.name,
                "title": statement.excluded.title,
                "description": statement.excluded.description,
                "transport_kind": statement.excluded.transport_kind,
                "transport_spec": statement.excluded.transport_spec,
                "repository_url": statement.excluded.repository_url,
                "version": statement.excluded.version,
                "is_latest": statement.excluded.is_latest,
                "risk_hints": statement.excluded.risk_hints,
                "last_seen_at": statement.excluded.last_seen_at,
                "fetched_at": statement.excluded.fetched_at,
                "updated_at": _utcnow_naive(),
            },
        )
        self.session.execute(statement)
        return True

    @staticmethod
    def _build_risk_hints(remotes: list, packages: list) -> dict[str, Any]:
        requires_credentials = False
        local_execution = False
        for remote in remotes:
            if not isinstance(remote, dict):
                continue
            for header in remote.get("headers") or []:
                if isinstance(header, dict) and header.get("isRequired") and header.get("isSecret"):
                    requires_credentials = True
        for package in packages:
            if not isinstance(package, dict):
                continue
            runtime = str(package.get("runtimeHint") or "").lower()
            if runtime in {"npx", "uvx", "node", "docker"}:
                local_execution = True
            for env in package.get("environmentVariables") or []:
                if isinstance(env, dict) and env.get("isRequired") and env.get("isSecret"):
                    requires_credentials = True
        return {
            "requires_credentials": requires_credentials,
            "local_execution": local_execution,
            "has_remote": bool(remotes),
            "remote_transports": sorted(
                {
                    str(remote.get("type") or "")
                    for remote in remotes
                    if isinstance(remote, dict) and remote.get("type")
                }
            ),
        }

    def _save_state(
        self, *, source: str, cursor: str, error: str, item_count: int
    ) -> None:
        try:
            state = (
                self.session.query(ToolCatalogSourceState)
                .filter(ToolCatalogSourceState.source == source)
                .one_or_none()
            )
            if state is None:
                state = ToolCatalogSourceState(source=source)
                self.session.add(state)
            state.cursor = (cursor or "")[:512]
            state.last_synced_at = _utcnow_naive()
            state.last_error = (error or "")[:2000]
            state.item_count = int(item_count or 0)
            self.session.commit()
        except Exception:
            logger.warning("工具目录同步状态写入失败", exc_info=True)
            self.session.rollback()

    # ------------------------------------------------------------------ 读取

    def list_catalog(
        self,
        *,
        current_page: int = 1,
        page_size: int = 20,
        keyword: str = "",
        source: str = "",
        status: str = "",
        transport_kind: str = "",
    ) -> dict[str, Any]:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = self.session.query(ToolSourceCatalog)
        keyword = (keyword or "").strip()
        if keyword:
            like_value = f"%{escape_like_pattern(keyword)}%"
            query = query.filter(
                or_(
                    ToolSourceCatalog.external_id.ilike(like_value),
                    ToolSourceCatalog.name.ilike(like_value),
                    ToolSourceCatalog.title.ilike(like_value),
                    ToolSourceCatalog.description.ilike(like_value),
                )
            )
        if source:
            query = query.filter(ToolSourceCatalog.source == source)
        if status:
            query = query.filter(ToolSourceCatalog.status == status)
        if transport_kind:
            query = query.filter(ToolSourceCatalog.transport_kind == transport_kind)
        total = query.count()
        rows = (
            query.order_by(ToolSourceCatalog.last_seen_at.desc())
            .offset((current_page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return {
            "list": [self.serialize(row) for row in rows],
            "paginator": {
                "total_record": total,
                "total_page": (total + page_size - 1) // page_size if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def get_catalog_stats(self) -> dict[str, Any]:
        total = self.session.query(func.count(ToolSourceCatalog.id)).scalar() or 0
        status_rows = (
            self.session.query(ToolSourceCatalog.status, func.count(ToolSourceCatalog.id))
            .group_by(ToolSourceCatalog.status)
            .all()
        )
        source_rows = (
            self.session.query(ToolSourceCatalog.source, func.count(ToolSourceCatalog.id))
            .group_by(ToolSourceCatalog.source)
            .all()
        )
        state = (
            self.session.query(ToolCatalogSourceState)
            .filter(ToolCatalogSourceState.source == MCP_REGISTRY_SOURCE)
            .one_or_none()
        )
        return {
            "total": int(total),
            "status_distribution": {str(status): int(count) for status, count in status_rows},
            "source_distribution": {str(source): int(count) for source, count in source_rows},
            "last_sync": {
                "source": MCP_REGISTRY_SOURCE,
                "last_synced_at": int(state.last_synced_at.replace(tzinfo=UTC).timestamp())
                if state and state.last_synced_at
                else None,
                "last_error": str(state.last_error or "") if state else "",
                "item_count": int(state.item_count or 0) if state else 0,
            },
        }

    def set_status(self, catalog_id, status: str, *, admin_user_id=None) -> dict[str, Any]:
        row = (
            self.session.query(ToolSourceCatalog)
            .filter(ToolSourceCatalog.id == catalog_id)
            .one_or_none()
        )
        if row is None:
            raise ValueError("目录项不存在")
        if status not in {"discovered", "approved", "rejected", "stale", "installed"}:
            raise ValueError("非法状态")
        before = self.serialize(row)
        row.status = status
        self.session.commit()
        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService().record(
                admin_user_id=admin_user_id,
                action="tool_catalog.set_status",
                resource_type="tool_source_catalog",
                resource_id=str(row.id),
                before_data=before,
                after_data=self.serialize(row),
            )
        except Exception:
            logger.warning("目录状态变更审计失败", exc_info=True)
        return self.serialize(row)

    @staticmethod
    def serialize(row: ToolSourceCatalog) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "source": row.source,
            "external_id": row.external_id,
            "name": row.name or "",
            "title": row.title or "",
            "description": row.description or "",
            "transport_kind": row.transport_kind or "",
            "transport_spec": row.transport_spec or {},
            "repository_url": row.repository_url or "",
            "version": row.version or "",
            "is_latest": bool(row.is_latest),
            "publisher_verified": bool(row.publisher_verified),
            "publisher_name": row.publisher_name or "",
            "risk_hints": row.risk_hints or {},
            "status": row.status or "",
            "installed_provider_id": row.installed_provider_id or "",
            "last_seen_at": int(row.last_seen_at.replace(tzinfo=UTC).timestamp())
            if row.last_seen_at
            else None,
        }
