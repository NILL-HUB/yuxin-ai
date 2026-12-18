"""外部工具目录同步（多源聚合：魔搭 MCP/Skills 目录 / 官方 MCP Registry / Smithery）。

定位：**只同步元数据**。不下载代码、不连接第三方服务、不保存任何凭证。
「安装」是审批通过后的独立动作（`ToolAcquisitionService.apply`）。

源开关与页数上限来自 admin `global_control_config.tool_catalog`：
- 魔搭（`modelscope`）默认开启：同步 MCP + Skills 元数据列表（空关键词分页）；
  管理端仍可用 `ExternalToolSearchService` 按关键词检索并人工收录；
- 官方 Registry / Smithery 默认关闭（英文全量条目不可评估，条款未确认）。

新增来源只需实现 `ToolCatalogAdapter` 并注册到 `ADAPTERS`，不改同步主流程。
"""

import logging
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

import requests
from sqlalchemy import func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from internal.extension.database_extension import db
from internal.lib.helper import escape_like_pattern
from internal.model import ToolCatalogSourceState, ToolSourceCatalog
from internal.service.external_tool_search_service import ExternalToolSearchService

logger = logging.getLogger(__name__)

MODELSCOPE_SOURCE = "modelscope"
MCP_REGISTRY_SOURCE = "mcp_registry"
SMITHERY_SOURCE = "smithery"

MCP_REGISTRY_BASE_URL = "https://registry.modelcontextprotocol.io/v0/servers"
SMITHERY_BASE_URL = "https://api.smithery.ai/servers"

DEFAULT_PAGE_SIZE = 100
# 默认每个源单次最多同步 10 页（魔搭每页 MCP+Skills 各 100 条，约 2000 条），
# 可通过 admin 全局配置 tool_catalog.sync_page_limit 调大。
DEFAULT_MAX_PAGES = 10
REQUEST_TIMEOUT_SECONDS = 30


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolCatalogAdapter(Protocol):
    """目录源适配器：只负责「拉一页 + 归一化」，不落库、不安装。"""

    source: str

    def fetch_page(self, *, cursor: str, page_size: int) -> tuple[list[dict[str, Any]], str]:
        """返回 `(entries, next_cursor)`；next_cursor 为空表示到底。"""


class McpRegistryAdapter:
    """官方 MCP Registry（匿名可读，cursor 分页，明确鼓励下游聚合）。"""

    source = MCP_REGISTRY_SOURCE

    def fetch_page(self, *, cursor: str, page_size: int) -> tuple[list[dict[str, Any]], str]:
        params: dict[str, Any] = {"limit": page_size, "version": "latest"}
        if cursor:
            params["cursor"] = cursor
        response = requests.get(
            MCP_REGISTRY_BASE_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:300]}")
        payload = response.json() or {}
        entries = [
            self._normalize(item)
            for item in (payload.get("servers") or [])
            if isinstance(item, dict)
        ]
        meta = payload.get("metadata") or {}
        return [entry for entry in entries if entry], str(meta.get("nextCursor") or "")

    def _normalize(self, item: dict[str, Any]) -> dict[str, Any] | None:
        server = item.get("server") or {}
        external_id = str(server.get("name") or "").strip()
        if not external_id:
            return None
        meta = item.get("_meta") or {}
        official_meta = meta.get("io.modelcontextprotocol.registry/official") or {}
        if official_meta.get("isLatest") is False:
            return None
        if str(official_meta.get("status") or "active") != "active":
            return None

        remotes = server.get("remotes") if isinstance(server.get("remotes"), list) else []
        packages = server.get("packages") if isinstance(server.get("packages"), list) else []
        repository = server.get("repository") if isinstance(server.get("repository"), dict) else {}
        return {
            "source": self.source,
            "external_id": external_id,
            "name": external_id,
            "title": str(server.get("title") or "")[:256],
            "description": str(server.get("description") or ""),
            "transport_kind": "remote" if remotes else ("package" if packages else ""),
            "transport_spec": {"remotes": remotes, "packages": packages},
            "repository_url": str(repository.get("url") or "")[:512],
            "version": str(server.get("version") or "")[:64],
            "is_latest": bool(official_meta.get("isLatest", True)),
            # 命名空间归属验证 ≠ 安全审计：保持 False，避免把「能发版」误读成「可信」
            "publisher_verified": False,
            "publisher_name": external_id.split("/")[0][:256] if "/" in external_id else "",
            "risk_hints": self._build_risk_hints(remotes, packages),
        }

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
            "has_package": bool(packages),
            "remote_transports": sorted(
                {
                    str(remote.get("type") or "")
                    for remote in remotes
                    if isinstance(remote, dict) and remote.get("type")
                }
            ),
        }


class SmitheryAdapter:
    """Smithery 目录（匿名可读）。

    注意：该源不返回可直接使用的 transport 配置（remote 布尔 + 平台托管），
    因此条目只能作为「发现/参考」；落入提案时规则引擎会判 C 档（人工确认安装方式）。
    """

    source = SMITHERY_SOURCE

    def fetch_page(self, *, cursor: str, page_size: int) -> tuple[list[dict[str, Any]], str]:
        try:
            page = int(cursor or "1")
        except (TypeError, ValueError):
            page = 1
        response = requests.get(
            SMITHERY_BASE_URL,
            params={"page": page, "pageSize": min(page_size, 100)},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:300]}")
        payload = response.json() or {}
        entries = [
            entry
            for entry in (self._normalize(item) for item in (payload.get("servers") or []))
            if entry
        ]
        pagination = payload.get("pagination") or {}
        total_pages = int(pagination.get("totalPages") or 0)
        next_cursor = str(page + 1) if page < total_pages else ""
        return entries, next_cursor

    def _normalize(self, item: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        external_id = str(item.get("qualifiedName") or item.get("id") or "").strip()
        if not external_id:
            return None
        if bool(item.get("inactive")) or bool(item.get("unlisted")):
            return None
        remote = bool(item.get("remote"))
        spec = {
            "remotes": [],
            "packages": [],
            "smithery": {
                "remote": remote,
                "is_deployed": bool(item.get("isDeployed")),
                "use_count": int(item.get("useCount") or 0),
                "homepage": str(item.get("homepage") or "")[:512],
                "by_smithery": bool(item.get("bySmithery")),
            },
        }
        return {
            "source": self.source,
            "external_id": external_id,
            "name": str(item.get("displayName") or external_id)[:256],
            "title": str(item.get("displayName") or "")[:256],
            "description": str(item.get("description") or ""),
            # 无直连 endpoint：标成 reference，安装时必须人工确认
            "transport_kind": "reference",
            "transport_spec": spec,
            "repository_url": str(item.get("homepage") or "")[:512],
            "version": "",
            "is_latest": True,
            "publisher_verified": bool(item.get("verified")),
            "publisher_name": str(item.get("namespace") or "")[:256],
            "risk_hints": {
                "requires_credentials": False,
                "local_execution": False,
                "has_remote": False,
                "has_package": False,
                "reference_only": True,
            },
        }


class ModelScopeCatalogAdapter:
    """魔搭目录（MCP + Skills，空关键词列表分页；供目录同步批量拉取元数据）。

    每步同时拉取同一页的 MCP 与 Skills 列表（各最多 100 条）并合并；
    两类都抓完（返回空或达到 TotalCount）时 cursor 置空结束。
    归一化复用 `ExternalToolSearchService`（单一权威），不重复实现字段映射。
    """

    source = MODELSCOPE_SOURCE

    def __init__(self) -> None:
        self._search = ExternalToolSearchService()

    def fetch_page(self, *, cursor: str, page_size: int) -> tuple[list[dict[str, Any]], str]:
        try:
            page = max(int(cursor or "1"), 1)
        except (TypeError, ValueError):
            page = 1
        size = max(min(int(page_size or DEFAULT_PAGE_SIZE), 100), 1)
        entries: list[dict[str, Any]] = []
        exhausted = 0
        for kind in ("mcp", "skill"):
            items, total = self._search.fetch_catalog_page(
                kind=kind, query="", page=page, page_size=size
            )
            entries.extend(items)
            if not items or (total > 0 and page * size >= total):
                exhausted += 1
        if exhausted >= 2 or not entries:
            return entries, ""
        return entries, str(page + 1)


ADAPTERS: dict[str, ToolCatalogAdapter] = {
    MODELSCOPE_SOURCE: ModelScopeCatalogAdapter(),
    MCP_REGISTRY_SOURCE: McpRegistryAdapter(),
    SMITHERY_SOURCE: SmitheryAdapter(),
}


class ToolCatalogService:
    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------ 同步

    def enabled_sources(self) -> list[str]:
        """按 admin 配置返回启用的目录源。"""
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            cfg = GlobalControlConfigService.get_tool_catalog()
        except Exception:
            logger.warning("tool_catalog 配置读取失败，不启用任何目录源", exc_info=True)
            cfg = {
                "modelscope_enabled": False,
                "mcp_registry_enabled": False,
                "smithery_enabled": False,
            }
        sources = []
        if bool(cfg.get("modelscope_enabled", False)):
            sources.append(MODELSCOPE_SOURCE)
        if bool(cfg.get("mcp_registry_enabled", False)):
            sources.append(MCP_REGISTRY_SOURCE)
        if bool(cfg.get("smithery_enabled", False)):
            sources.append(SMITHERY_SOURCE)
        return sources

    def sync_all_sources(
        self,
        *,
        sources: list[str] | None = None,
        max_pages: int | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        """遍历启用的目录源逐个同步；单源失败不影响其它源。"""
        selected = sources or self.enabled_sources()
        limit = int(max_pages or self._configured_page_limit())
        results = []
        for source in selected:
            adapter = ADAPTERS.get(source)
            if adapter is None:
                results.append({"source": source, "error": "unknown_source", "upserted": 0})
                continue
            results.append(
                self._sync_one(adapter, max_pages=limit, page_size=page_size)
            )
        total_upserted = sum(int(item.get("upserted") or 0) for item in results)
        return {"sources": selected, "results": results, "upserted": total_upserted}

    def _configured_page_limit(self) -> int:
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            return int(GlobalControlConfigService.get_tool_catalog().get("sync_page_limit") or DEFAULT_MAX_PAGES)
        except Exception:
            return DEFAULT_MAX_PAGES

    def _sync_one(
        self,
        adapter: ToolCatalogAdapter,
        *,
        max_pages: int,
        page_size: int,
    ) -> dict[str, Any]:
        cursor = ""
        pages = 0
        upserted = 0
        skipped = 0
        error = ""
        try:
            while pages < max_pages:
                entries, cursor = adapter.fetch_page(cursor=cursor, page_size=page_size)
                for entry in entries:
                    if self._upsert_entry(entry):
                        upserted += 1
                    else:
                        skipped += 1
                pages += 1
                if not cursor or not entries:
                    break
        except Exception as exc:
            logger.exception("工具目录同步失败 source=%s", adapter.source)
            error = str(exc)[:2000]
        finally:
            self._save_state(
                source=adapter.source, cursor=cursor, error=error, item_count=upserted
            )
        logger.info(
            "工具目录同步 source=%s pages=%s upserted=%s skipped=%s error=%s",
            adapter.source,
            pages,
            upserted,
            skipped,
            error,
        )
        return {
            "source": adapter.source,
            "pages": pages,
            "upserted": upserted,
            "skipped": skipped,
            "error": error,
        }

    def _upsert_entry(self, entry: dict[str, Any]) -> bool:
        external_id = str(entry.get("external_id") or "").strip()
        source = str(entry.get("source") or "").strip()
        if not external_id or not source:
            return False
        values = {
            "id": uuid4(),
            "source": source,
            "kind": str(entry.get("kind") or "mcp")[:32],
            "external_id": external_id,
            "name": str(entry.get("name") or external_id)[:256],
            "title": str(entry.get("title") or "")[:256],
            "description": str(entry.get("description") or ""),
            "transport_kind": str(entry.get("transport_kind") or "")[:32],
            "transport_spec": entry.get("transport_spec") or {},
            "repository_url": str(entry.get("repository_url") or "")[:512],
            "version": str(entry.get("version") or "")[:64],
            "is_latest": bool(entry.get("is_latest", True)),
            "publisher_verified": bool(entry.get("publisher_verified", False)),
            "publisher_name": str(entry.get("publisher_name") or "")[:256],
            "risk_hints": entry.get("risk_hints") or {},
            "license_note": str(entry.get("license_note") or ""),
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
                "publisher_verified": statement.excluded.publisher_verified,
                "publisher_name": statement.excluded.publisher_name,
                "risk_hints": statement.excluded.risk_hints,
                "last_seen_at": statement.excluded.last_seen_at,
                "fetched_at": statement.excluded.fetched_at,
                "updated_at": _utcnow_naive(),
            },
        )
        self.session.execute(statement)
        return True

    def _save_state(
        self, *, source: str, cursor: str, error: str, item_count: int
    ) -> None:
        try:
            self.session.commit()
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
            logger.warning("工具目录同步状态写入失败 source=%s", source, exc_info=True)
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
        kind: str = "",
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
        if kind:
            query = query.filter(ToolSourceCatalog.kind == kind)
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
        states = self.session.query(ToolCatalogSourceState).all()
        enabled = self.enabled_sources()
        states_by_source = {str(state.source): state for state in states}
        source_states: list[dict[str, Any]] = []
        for source_name in enabled:
            state = states_by_source.get(source_name)
            source_states.append({
                "source": source_name,
                "last_synced_at": int(state.last_synced_at.replace(tzinfo=UTC).timestamp())
                if state is not None and state.last_synced_at
                else None,
                "last_error": str(state.last_error or "") if state is not None else "",
                "item_count": int(state.item_count or 0) if state is not None else 0,
            })
        return {
            "total": int(total),
            "status_distribution": {str(status): int(count) for status, count in status_rows},
            "source_distribution": {str(source): int(count) for source, count in source_rows},
            "enabled_sources": enabled,
            "sources": source_states,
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

    def import_entries(
        self,
        entries: list[dict[str, Any]],
        *,
        status: str = "discovered",
    ) -> list[dict[str, Any]]:
        """收录外部检索结果（魔搭 MCP / Skills）到目录。

        - 只接受 ``source == "modelscope"`` 的归一化结果（ExternalToolSearchService）；
        - 重复收录按 ``(source, external_id)`` 更新元数据，**不覆盖已有状态**
          （人工通过/拒绝的结论不会被再次收录改掉）；
        - 返回落库后的目录行（含 catalog id），供获取提案引用。
        """
        if status not in {"discovered", "approved", "rejected"}:
            raise ValueError("非法状态")
        imported: list[dict[str, Any]] = []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("source") or "").strip() != "modelscope":
                continue
            external_id = str(entry.get("external_id") or "").strip()
            if not external_id:
                continue
            values = {
                "id": uuid4(),
                "source": "modelscope",
                "kind": str(entry.get("kind") or "mcp")[:32],
                "external_id": external_id,
                "name": str(entry.get("name") or external_id)[:256],
                "title": str(entry.get("title") or "")[:256],
                "description": str(entry.get("description") or ""),
                "transport_kind": str(entry.get("transport_kind") or "")[:32],
                "transport_spec": entry.get("transport_spec") or {},
                "repository_url": str(entry.get("source_url") or "")[:512],
                "version": str(entry.get("version") or "")[:64],
                "is_latest": True,
                "publisher_verified": False,
                "publisher_name": "",
                "risk_hints": entry.get("risk_hints") or {},
                "license_note": str(entry.get("license") or "")[:2000],
                "status": status,
                "last_seen_at": _utcnow_naive(),
                "fetched_at": _utcnow_naive(),
            }
            statement = pg_insert(ToolSourceCatalog).values(**values)
            statement = statement.on_conflict_do_update(
                constraint="uq_tool_source_catalog_source_external",
                set_={
                    "kind": statement.excluded.kind,
                    "name": statement.excluded.name,
                    "title": statement.excluded.title,
                    "description": statement.excluded.description,
                    "transport_kind": statement.excluded.transport_kind,
                    "transport_spec": statement.excluded.transport_spec,
                    "repository_url": statement.excluded.repository_url,
                    "risk_hints": statement.excluded.risk_hints,
                    "license_note": statement.excluded.license_note,
                    "last_seen_at": statement.excluded.last_seen_at,
                    "fetched_at": statement.excluded.fetched_at,
                    "updated_at": _utcnow_naive(),
                },
            )
            self.session.execute(statement)
            row = (
                self.session.query(ToolSourceCatalog)
                .filter(
                    ToolSourceCatalog.source == "modelscope",
                    ToolSourceCatalog.external_id == external_id,
                )
                .one_or_none()
            )
            if row is not None:
                imported.append(self.serialize(row))
        self.session.commit()
        return imported

    @staticmethod
    def serialize(row: ToolSourceCatalog) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "source": row.source,
            "kind": row.kind or "mcp",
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
