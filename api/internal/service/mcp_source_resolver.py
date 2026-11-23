"""MCP 开源探测与收录方式决策（**单一权威**）。

用户决策（2026-11-23）：**能收录就收录，只有「只存在于远端、代码不可得」时才直连远端。**
工具自动进化（`ToolAcquisitionService`）、admin 收录与人工排查都通过本模块判断，
禁止在调用点各写一套「有没有开源包」的规则。

判定产物（`resolve_spec` / `resolve` 的统一返回）：

- `policy="local"`：npm / PyPI 包可用 → 平台容器内 stdio 执行（`command`/`args`）；
- `policy="remote"`：只有托管端点 → 远端直连（`transport`/`url`）；
- `policy="unavailable"`：既无可用包也无远端 → 需要人工处理。

探测来源：
- npm registry（`registry.npmjs.org`）：版本、仓库、许可证；
- PyPI JSON API：版本、项目主页、许可证；
- 目录 `transport_spec` 里声明的 packages/remotes（优先于外部探测，省一次网络）。
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

NPM_REGISTRY = "https://registry.npmjs.org"
NPM_SEARCH = "https://registry.npmjs.org/-/v1/search"
PYPI_JSON = "https://pypi.org/pypi/{name}/json"

_DEFAULT_TIMEOUT = 8.0
_DEFAULT_TTL = 3600.0
_PROBE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _cache_get(key: str, ttl: float) -> dict[str, Any] | None:
    hit = _PROBE_CACHE.get(key)
    if not hit:
        return None
    stored_at, value = hit
    if time.monotonic() - stored_at > ttl:
        _PROBE_CACHE.pop(key, None)
        return None
    return value


def _cache_set(key: str, value: dict[str, Any]) -> None:
    # 缓存只是省钱省时，不设容量上限：key 数量级是「工具数」，有界。
    _PROBE_CACHE[key] = (time.monotonic(), value)


def clear_probe_cache() -> None:
    """清空探测缓存（测试隔离 / 运维刷新）。"""
    _PROBE_CACHE.clear()


def _looks_like_pypi(identifier: str) -> bool:
    # 简单启发：npm 包可能带 scope（@x/y）或含 -/_；PyPI 包名不含 @ 与 /
    return "@" not in identifier and "/" not in identifier


def _runtime_to_command(runtime: str, identifier: str) -> tuple[str, list[str]]:
    runtime = str(runtime or "").strip().lower()
    if runtime in {"npx", "npm"}:
        return "npx", ["-y", identifier]
    if runtime in {"uvx", "uv"}:
        return "uvx", [identifier]
    if runtime in {"docker", "podman"}:
        # 容器内不跑容器：交给调用方按「不推荐」处理
        return "", []
    # 未声明 runtime：按包名形状猜（scope/无点号 → npm；否则 PyPI 模块）
    if identifier.startswith("@") or "." not in identifier:
        return "npx", ["-y", identifier]
    return "uvx", [identifier]


class McpSourceResolver:
    """探测包可用性并给出收录方式（本地优先）。"""

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        ttl: float = _DEFAULT_TTL,
    ) -> None:
        self._session = session
        self._timeout = timeout
        self._ttl = ttl

    # ------------------------------------------------------------------ #
    #  网络探测                                                            #
    # ------------------------------------------------------------------ #

    def _get(self) -> requests.Session:
        if self._session is None:
            session = requests.Session()
            # 与 MCP 工厂一致：直连公网，不继承进程里可能存在的错误代理。
            session.trust_env = False
            self._session = session
        return self._session

    def probe_npm(self, identifier: str) -> dict[str, Any]:
        """查 npm 包是否存在；返回版本/仓库/许可证。"""
        identifier = str(identifier or "").strip()
        if not identifier:
            return {"exists": False, "identifier": "", "kind": "npm"}
        cache_key = f"npm:{identifier}"
        cached = _cache_get(cache_key, self._ttl)
        if cached is not None:
            return cached
        url = f"{NPM_REGISTRY}/{quote(identifier, safe='')}"
        result: dict[str, Any] = {"exists": False, "identifier": identifier, "kind": "npm"}
        try:
            resp = self._get().get(url, timeout=self._timeout)
            if int(getattr(resp, "status_code", 0) or 0) == 200:
                payload = resp.json() if callable(getattr(resp, "json", None)) else {}
                latest = str((payload.get("dist-tags") or {}).get("latest") or "")
                version_block = (payload.get("versions") or {}).get(latest) or {}
                repository = version_block.get("repository") or payload.get("repository") or {}
                if isinstance(repository, dict):
                    repository = repository.get("url") or ""
                result = {
                    "exists": True,
                    "identifier": identifier,
                    "kind": "npm",
                    "version": latest or str(payload.get("version") or ""),
                    "repository": str(repository or ""),
                    "license": str(version_block.get("license") or payload.get("license") or ""),
                    "description": str(version_block.get("description") or payload.get("description") or "")[:500],
                }
        except Exception as exc:
            logger.debug("npm 探测失败 %s: %s", identifier, exc)
        _cache_set(cache_key, result)
        return result

    def probe_pypi(self, identifier: str) -> dict[str, Any]:
        """查 PyPI 包是否存在；返回版本/项目主页/许可证。"""
        identifier = str(identifier or "").strip()
        if not identifier:
            return {"exists": False, "identifier": "", "kind": "pypi"}
        cache_key = f"pypi:{identifier}"
        cached = _cache_get(cache_key, self._ttl)
        if cached is not None:
            return cached
        result: dict[str, Any] = {"exists": False, "identifier": identifier, "kind": "pypi"}
        try:
            resp = self._get().get(PYPI_JSON.format(name=identifier), timeout=self._timeout)
            if int(getattr(resp, "status_code", 0) or 0) == 200:
                info = ((resp.json() or {}).get("info") or {})
                project_urls = info.get("project_urls") or {}
                repository = ""
                if isinstance(project_urls, dict):
                    for key in ("Source", "Repository", "Source Code", "Homepage", "Code"):
                        value = project_urls.get(key)
                        if value:
                            repository = str(value)
                            break
                result = {
                    "exists": True,
                    "identifier": identifier,
                    "kind": "pypi",
                    "version": str(info.get("version") or ""),
                    "repository": repository or str(info.get("home_page") or ""),
                    "license": str(info.get("license") or ""),
                    "description": str(info.get("summary") or "")[:500],
                }
        except Exception as exc:
            logger.debug("PyPI 探测失败 %s: %s", identifier, exc)
        _cache_set(cache_key, result)
        return result

    def search_npm(self, text: str, *, size: int = 5) -> list[dict[str, Any]]:
        """按关键词搜 npm（用于「工具名 → 开源包」探测）。"""
        text = str(text or "").strip()
        if not text:
            return []
        cache_key = f"npm-search:{text}:{size}"
        cached = _cache_get(cache_key, self._ttl)
        if cached is not None:
            return list(cached.get("items") or [])
        items: list[dict[str, Any]] = []
        try:
            resp = self._get().get(
                NPM_SEARCH,
                params={"text": text, "size": max(1, min(int(size), 10))},
                timeout=self._timeout,
            )
            if int(getattr(resp, "status_code", 0) or 0) == 200:
                for obj in ((resp.json() or {}).get("objects") or []):
                    package = obj.get("package") or {}
                    links = package.get("links") or {}
                    items.append(
                        {
                            "identifier": str(package.get("name") or ""),
                            "kind": "npm",
                            "version": str(package.get("version") or ""),
                            "repository": str(links.get("repository") or links.get("homepage") or ""),
                            "description": str(package.get("description") or "")[:300],
                            "exists": True,
                        }
                    )
        except Exception as exc:
            logger.debug("npm 搜索失败 %s: %s", text, exc)
        _cache_set(cache_key, {"items": items})
        return items

    # ------------------------------------------------------------------ #
    #  决策                                                                #
    # ------------------------------------------------------------------ #

    def _local_from_package(
        self, identifier: str, runtime: str, probe: dict[str, Any]
    ) -> dict[str, Any]:
        command, args = _runtime_to_command(runtime or str(probe.get("kind") or ""), identifier)
        return {
            "policy": "local",
            "transport": "stdio",
            "command": command,
            "args": args,
            "url": "",
            "package": {
                "identifier": identifier,
                "kind": str(probe.get("kind") or ""),
                "version": str(probe.get("version") or ""),
                "runtime": runtime or str(probe.get("kind") or ""),
            },
            "source_url": str(probe.get("repository") or ""),
            "reason": (
                f"{probe.get('kind')} 包可用（{identifier}"
                + (f"@{probe.get('version')}" if probe.get("version") else "")
                + "）→ 本地收录"
            ),
        }

    def resolve_spec(self, spec: dict[str, Any] | None) -> dict[str, Any]:
        """按目录 `transport_spec` 决策：包优先（本地收录），否则远端直连。"""
        spec = spec if isinstance(spec, dict) else {}
        packages = [item for item in (spec.get("packages") or []) if isinstance(item, dict)]
        remotes = [item for item in (spec.get("remotes") or []) if isinstance(item, dict)]

        for package in packages:
            identifier = str(package.get("identifier") or "").strip()
            if not identifier:
                continue
            runtime = str(package.get("runtimeHint") or "").strip().lower()
            probe = (
                self.probe_pypi(identifier) if _looks_like_pypi(identifier) and runtime in {"", "uvx", "uv"} else {}
            )
            if not probe or not probe.get("exists"):
                probe = self.probe_npm(identifier)
            if probe.get("exists"):
                return self._local_from_package(identifier, runtime, probe)

        if remotes:
            remote = remotes[0]
            return {
                "policy": "remote",
                "transport": str(remote.get("type") or "streamable_http"),
                "command": "",
                "args": [],
                "url": str(remote.get("url") or ""),
                "package": None,
                "source_url": "",
                "reason": "无可用的开源安装包 → 远端直连",
            }

        return {
            "policy": "unavailable",
            "transport": "",
            "command": "",
            "args": [],
            "url": "",
            "package": None,
            "source_url": "",
            "reason": "既无可用安装包也无远端端点",
        }

    def resolve(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        """通用探测：`{spec}` 走目录决策；`{identifier}` / `{name}` 走包探测；`{url}` 判远端。

        返回 `decision` 与 `candidates`（包候选），供 admin 收录与工具进化起草提案。
        """
        payload = payload if isinstance(payload, dict) else {}
        spec = payload.get("spec")
        if isinstance(spec, dict) and (spec.get("packages") or spec.get("remotes")):
            decision = self.resolve_spec(spec)
            return {**decision, "candidates": []}

        identifier = str(payload.get("identifier") or "").strip()
        name = str(payload.get("name") or "").strip()
        url = str(payload.get("url") or "").strip()

        candidates: list[dict[str, Any]] = []
        if identifier:
            for probe in (self.probe_npm(identifier), self.probe_pypi(identifier)):
                if probe.get("exists"):
                    candidates.append(probe)
        elif name:
            # 先按原名搜，再补一次 `<name> mcp`：npm 搜索对「MCP server」类包，
            # 原名常被同名库/SDK 占满（实测 pdf/sqlite/time 均如此）。
            seen: set[str] = set()
            # 官方 scope 精确探测：搜索排序不稳定（同一关键词可能返回社区包），
            # 自动安装不能靠运气。`sequential thinking` → server-sequential-thinking。
            slug = "-".join(
                part
                for part in re.split(r"[^a-z0-9]+", name.lower())
                if part
            )
            if slug:
                for identifier in (
                    f"@modelcontextprotocol/server-{slug}",
                    f"@modelcontextprotocol/{slug}",
                ):
                    probe = self.probe_npm(identifier)
                    if probe.get("exists") and identifier not in seen:
                        seen.add(identifier)
                        # 放最前：调用方可能只取前 N 个候选，官方包不能被截掉
                        candidates.insert(0, probe)
            # 第三路显式带上官方 scope：npm 搜索排序不稳定（实测同一关键词
            # 有时返回社区包、有时返回官方包），自动安装不能靠运气。
            for query in (name, f"{name} mcp", f"modelcontextprotocol {name}"):
                for item in self.search_npm(query, size=6):
                    identifier = str(item.get("identifier") or "")
                    if identifier and identifier not in seen:
                        seen.add(identifier)
                        candidates.append(item)
            # PyPI 无搜索 API：按常见命名变体精确探测
            for variant in (name, f"mcp-server-{name}", f"{name}-mcp", f"mcp-{name}"):
                probe = self.probe_pypi(variant)
                if probe.get("exists") and probe.get("identifier") not in seen:
                    seen.add(str(probe.get("identifier") or ""))
                    candidates.append(probe)
            # 只保留像 MCP server 的候选（名字/描述含 mcp），避免把普通 npm 库当工具
            mcp_like = [
                item
                for item in candidates
                if "mcp" in f"{item.get('identifier') or ''} {item.get('description') or ''}".lower()
            ]
            if mcp_like:
                candidates = mcp_like

        if candidates:
            first = candidates[0]
            runtime = "npx" if first.get("kind") == "npm" else "uvx"
            decision = self._local_from_package(str(first.get("identifier") or ""), runtime, first)
            return {**decision, "candidates": candidates}

        if url:
            return {
                "policy": "remote",
                "transport": "streamable_http",
                "command": "",
                "args": [],
                "url": url,
                "package": None,
                "source_url": "",
                "reason": "未找到可安装包 → 远端直连（请在 admin 补充来源）",
                "candidates": [],
            }

        return {
            "policy": "unavailable",
            "transport": "",
            "command": "",
            "args": [],
            "url": "",
            "package": None,
            "source_url": "",
            "reason": "未找到可安装包，也没有可用的远端端点",
            "candidates": [],
        }
