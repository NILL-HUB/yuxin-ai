"""外部工具按需检索：魔搭 MCP 广场 + Skills 市场（只读、不落库）。

设计边界（2026-11-27）：
- 只做关键词搜索与字段归一化，**不下载代码、不执行脚本、不写目录**；
- 收录由 ``ToolCatalogService.import_entries`` 负责，装配由
  ``ToolAcquisitionService`` 审批后执行；
- 单次请求 8s 超时，失败降级为空列表（不阻断缺口记录/提案）；
- 进程内 TTL 缓存 30 分钟，避免同一缺口反复打外部 API（多 worker 各自缓存，可接受）。

魔搭接口均为匿名可读（2026-11-27 实测）：
- MCP 列表：``PUT /api/v1/dolphin/mcpServers``
- Skill 列表：``PUT /api/v1/dolphin/skills``
- Skill 详情：``GET /api/v1/skills/{path}/{name}``（返回 SKILL.md 全文）
- Skill 仓库：``https://www.modelscope.cn/skills/{path}/{name}.git``（装配时 clone）
"""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

SOURCE = "modelscope"
MCP_SEARCH_URL = "https://modelscope.cn/api/v1/dolphin/mcpServers"
SKILL_SEARCH_URL = "https://modelscope.cn/api/v1/dolphin/skills"
SKILL_DETAIL_URL = "https://modelscope.cn/api/v1/skills/{path}/{name}"
SKILL_GIT_BASE = "https://www.modelscope.cn/skills/{path}/{name}.git"

REQUEST_TIMEOUT_SECONDS = 8
CACHE_TTL_SECONDS = 30 * 60
MAX_PAGE_SIZE = 10
# 目录批量同步允许的单页大小（实测魔搭列表接口 PageSize=100 正常返回）
MAX_CATALOG_PAGE_SIZE = 100

_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    cached = _CACHE.get(key)
    if not cached:
        return None
    expires_at, value = cached
    if expires_at < time.time():
        _CACHE.pop(key, None)
        return None
    return value


def _cache_set(key: str, value: list[dict[str, Any]]) -> None:
    if len(_CACHE) > 500:
        # 简单防膨胀：过期项先清，仍超限则丢最早的一半
        now = time.time()
        for stale in [k for k, (expires, _) in _CACHE.items() if expires < now]:
            _CACHE.pop(stale, None)
        if len(_CACHE) > 500:
            for stale in list(_CACHE.keys())[:250]:
                _CACHE.pop(stale, None)
    _CACHE[key] = (time.time() + CACHE_TTL_SECONDS, value)


def _headers() -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "yujianwo-tool-catalog/1.0",
        "Referer": "https://modelscope.cn/",
    }


def _transport_type(raw: str) -> str:
    value = raw.strip().lower().replace("-", "_")
    if "sse" in value:
        return "sse"
    if "http" in value:
        return "streamable_http"
    return "streamable_http"


class ExternalToolSearchService:
    """魔搭 MCP + Skills 统一检索（只读）。"""

    def search(
        self,
        *,
        kind: str,
        query: str,
        page: int = 1,
        page_size: int = MAX_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        kind = _normalize_text(kind).lower() or "mcp"
        if kind not in {"mcp", "skill"}:
            raise ValueError("kind 必须为 mcp/skill 之一")
        text = _normalize_text(query)
        if not text:
            return []
        page = max(int(page or 1), 1)
        page_size = max(min(int(page_size or MAX_PAGE_SIZE), MAX_PAGE_SIZE), 1)
        cache_key = f"{kind}:{text}:{page}:{page_size}"
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
        try:
            entries = (
                self._search_mcp(text, page, page_size)
                if kind == "mcp"
                else self._search_skill(text, page, page_size)
            )
        except Exception:
            logger.warning(
                "魔搭检索失败 kind=%s query=%s（降级为空）", kind, text, exc_info=True
            )
            entries = []
        _cache_set(cache_key, entries)
        return entries

    def fetch_skill_readme(self, path: str, name: str) -> dict[str, Any]:
        """取 Skill 详情（含 SKILL.md 全文）；失败返回空 dict。"""
        path = _normalize_text(path)
        name = _normalize_text(name)
        if not path or not name:
            return {}
        url = SKILL_DETAIL_URL.format(path=path, name=name)
        try:
            response = requests.get(
                url, timeout=REQUEST_TIMEOUT_SECONDS, headers=_headers()
            )
            if response.status_code != 200:
                return {}
            payload = response.json() or {}
            data = payload.get("Data") if isinstance(payload, dict) else None
            return data if isinstance(data, dict) else {}
        except Exception:
            logger.warning("魔搭 Skill 详情失败 path=%s name=%s", path, name, exc_info=True)
            return {}

    @staticmethod
    def skill_git_url(path: str, name: str) -> str:
        return SKILL_GIT_BASE.format(path=_normalize_text(path), name=_normalize_text(name))

    def fetch_catalog_page(
        self,
        *,
        kind: str,
        query: str = "",
        page: int = 1,
        page_size: int = MAX_CATALOG_PAGE_SIZE,
    ) -> tuple[list[dict[str, Any]], int]:
        """目录批量同步专用：允许空关键词、单页最多 100 条、不走按需检索缓存。

        返回 `(归一化条目, 总数)`；HTTP/网络异常直接抛出，由同步器记录到
        `tool_catalog_source_state.last_error`（不能像按需检索那样静默降级为空）。
        """
        normalized_kind = _normalize_text(kind).lower() or "mcp"
        if normalized_kind not in {"mcp", "skill"}:
            raise ValueError("kind 必须为 mcp/skill 之一")
        safe_page = max(int(page or 1), 1)
        safe_size = max(min(int(page_size or MAX_CATALOG_PAGE_SIZE), MAX_CATALOG_PAGE_SIZE), 1)
        text = _normalize_text(query)
        if normalized_kind == "mcp":
            return self._fetch_mcp_page(text, safe_page, safe_size)
        return self._fetch_skill_page(text, safe_page, safe_size)

    # ------------------------------------------------------------------ MCP

    def _search_mcp(self, query: str, page: int, page_size: int) -> list[dict[str, Any]]:
        entries, _total = self._fetch_mcp_page(query, page, page_size)
        return entries

    def _fetch_mcp_page(
        self, query: str, page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int]:
        response = requests.put(
            MCP_SEARCH_URL,
            json={"PageSize": page_size, "PageNumber": page, "Query": query, "Criterion": []},
            timeout=REQUEST_TIMEOUT_SECONDS,
            headers=_headers(),
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}")
        payload = response.json() or {}
        data = payload.get("Data") or {}
        # 魔搭 MCP 列表结构：Data.McpServer = {McpServers: [...], TotalCount}
        container = data.get("McpServer") if isinstance(data, dict) else None
        servers = container.get("McpServers") if isinstance(container, dict) else None
        try:
            total = int((container or {}).get("TotalCount") or 0) if isinstance(container, dict) else 0
        except (TypeError, ValueError):
            total = 0
        if not isinstance(servers, list):
            return [], total
        entries = [
            entry
            for entry in (self._normalize_mcp(item) for item in servers)
            if entry
        ]
        return entries, total

    def _normalize_mcp(self, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        server_id = _normalize_text(item.get("Id"))
        name = _normalize_text(item.get("Name"))
        if not server_id or not name:
            return None
        remotes: list[dict[str, Any]] = []
        deployed_url = _normalize_text(item.get("DeployedUrl"))
        if bool(item.get("Hosted")) and deployed_url:
            remotes.append(
                {
                    "type": _transport_type(_normalize_text(item.get("DeployedUrlTransportType"))),
                    "url": deployed_url,
                }
            )
        env_schema = item.get("EnvSchema") if isinstance(item.get("EnvSchema"), dict) else {}
        required_env = env_schema.get("required") if isinstance(env_schema.get("required"), list) else []
        categories = item.get("Category") if isinstance(item.get("Category"), list) else []
        return {
            "source": SOURCE,
            "kind": "mcp",
            "external_id": f"modelscope:mcp:{server_id}",
            "name": name[:256],
            "title": (_normalize_text(item.get("ChineseName")) or name)[:256],
            "description": _normalize_text(item.get("AbstractCN"))
            or _normalize_text(item.get("Abstract")),
            "category": ",".join(str(c) for c in categories[:3])[:256],
            "license": _normalize_text(item.get("License"))[:256],
            "source_url": _normalize_text(item.get("FromSiteUrl"))[:512],
            "popularity": int(item.get("CallVolume") or 0),
            "transport_kind": "remote" if remotes else "reference",
            "transport_spec": {"remotes": remotes, "packages": []},
            "risk_hints": {
                "requires_credentials": bool(required_env),
                "local_execution": False,
                "reference_only": not bool(remotes),
                "has_remote": bool(remotes),
            },
            "has_scripts": None,
        }

    # ------------------------------------------------------------------ Skill

    def _search_skill(self, query: str, page: int, page_size: int) -> list[dict[str, Any]]:
        entries, _total = self._fetch_skill_page(query, page, page_size)
        return entries

    def _fetch_skill_page(
        self, query: str, page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int]:
        response = requests.put(
            SKILL_SEARCH_URL,
            json={
                "PageSize": page_size,
                "PageNumber": page,
                "Query": query,
                "Sort": "Default",
                "Criterion": [],
                "WithTopCollection": False,
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
            headers=_headers(),
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}")
        payload = response.json() or {}
        data = payload.get("Data") or {}
        skills = data.get("SkillList") or []
        try:
            total = int(data.get("TotalCount") or 0) if isinstance(data, dict) else 0
        except (TypeError, ValueError):
            total = 0
        if not isinstance(skills, list):
            return [], total
        entries = [
            entry
            for entry in (self._normalize_skill(item) for item in skills)
            if entry
        ]
        return entries, total

    def _normalize_skill(self, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        path = _normalize_text(item.get("Path"))
        name = _normalize_text(item.get("Name"))
        if not path or not name:
            return None
        category = item.get("L1") if isinstance(item.get("L1"), dict) else {}
        return {
            "source": SOURCE,
            "kind": "skill",
            "external_id": f"modelscope:skill:{path}/{name}",
            "name": name[:256],
            "title": (_normalize_text(item.get("DisplayName")) or name)[:256],
            "description": _normalize_text(item.get("Description"))
            or _normalize_text(item.get("DescriptionEn")),
            "category": _normalize_text(category.get("ChineseName"))[:256],
            "license": _normalize_text(item.get("License"))[:256],
            "source_url": _normalize_text(item.get("SourceURL"))[:512],
            "popularity": int(item.get("DownloadCount") or 0),
            "transport_kind": "skill",
            "transport_spec": {
                "git_url": self.skill_git_url(path, name),
                "path": path,
                "name": name,
                "readme_excerpt": _normalize_text(item.get("ReadMeContent"))[:2000],
            },
            "risk_hints": {
                "requires_credentials": False,
                "local_execution": False,
                "skill": True,
                "has_scripts": None,
            },
            "has_scripts": None,
        }
