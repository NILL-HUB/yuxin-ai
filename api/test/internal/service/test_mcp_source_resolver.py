"""MCP 开源探测与收录方式决策测试。

锁定「开源优先」策略（2026-11-23 用户决策）：
- 目录里有可安装包（npm/PyPI）→ `policy=local`（平台内 stdio 执行）；
- 只有远端端点 → `policy=remote`；
- 工具自动进化与 admin 收录共用这一份决策，不得各写一套。
"""
from __future__ import annotations

from internal.service.mcp_source_resolver import (
    McpSourceResolver,
    _runtime_to_command,
    clear_probe_cache,
)


class _Resp:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, mapping: dict[str, _Resp]):
        self.mapping = mapping
        self.calls: list[str] = []
        self.trust_env = True

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        return self.mapping.get(url, _Resp(404))


def _npm_payload(name: str, version: str = "1.2.3") -> dict:
    return {
        "dist-tags": {"latest": version},
        "versions": {
            version: {
                "repository": {"type": "git", "url": "https://github.com/acme/demo.git"},
                "license": "MIT",
                "description": "demo mcp server",
            }
        },
    }


def _pypi_payload(name: str, version: str = "0.4.0") -> dict:
    return {
        "info": {
            "version": version,
            "license": "Apache-2.0",
            "summary": "demo python mcp",
            "project_urls": {"Source": "https://github.com/acme/demo-py"},
            "home_page": "https://example.com",
        }
    }


def setup_function():
    clear_probe_cache()


def test_probe_npm_should_parse_version_repository_and_license():
    session = _FakeSession(
        {"https://registry.npmjs.org/%40upstash%2Fcontext7-mcp": _Resp(200, _npm_payload("x"))}
    )
    probe = McpSourceResolver(session=session).probe_npm("@upstash/context7-mcp")

    assert probe["exists"] is True
    assert probe["version"] == "1.2.3"
    assert probe["repository"] == "https://github.com/acme/demo.git"
    assert probe["license"] == "MIT"


def test_probe_pypi_should_pick_source_url():
    session = _FakeSession(
        {"https://pypi.org/pypi/mcp-server-fetch/json": _Resp(200, _pypi_payload("mcp-server-fetch"))}
    )
    probe = McpSourceResolver(session=session).probe_pypi("mcp-server-fetch")

    assert probe["exists"] is True
    assert probe["version"] == "0.4.0"
    assert probe["repository"] == "https://github.com/acme/demo-py"


def test_resolve_spec_should_prefer_local_package_over_remote():
    """同一目录项同时有包与远端：按用户决策必须本地收录。"""
    session = _FakeSession(
        {"https://registry.npmjs.org/%40upstash%2Fcontext7-mcp": _Resp(200, _npm_payload("x"))}
    )
    decision = McpSourceResolver(session=session).resolve_spec(
        {
            "packages": [{"identifier": "@upstash/context7-mcp", "runtimeHint": "npx"}],
            "remotes": [{"type": "streamable_http", "url": "https://mcp.context7.com/mcp"}],
        }
    )

    assert decision["policy"] == "local"
    assert decision["transport"] == "stdio"
    assert decision["command"] == "npx"
    assert decision["args"] == ["-y", "@upstash/context7-mcp"]
    assert decision["url"] == ""
    assert "本地收录" in decision["reason"]


def test_resolve_spec_should_fall_back_to_remote_when_package_missing():
    session = _FakeSession({})  # 全部 404
    decision = McpSourceResolver(session=session).resolve_spec(
        {
            "packages": [{"identifier": "@nobody/missing-mcp", "runtimeHint": "npx"}],
            "remotes": [{"type": "streamable_http", "url": "https://example.com/mcp"}],
        }
    )

    assert decision["policy"] == "remote"
    assert decision["transport"] == "streamable_http"
    assert decision["url"] == "https://example.com/mcp"


def test_resolve_spec_should_report_unavailable_without_package_or_remote():
    decision = McpSourceResolver(session=_FakeSession({})).resolve_spec({})

    assert decision["policy"] == "unavailable"


def test_resolve_by_name_should_search_npm_and_probe_pypi_variants():
    search_url = "https://registry.npmjs.org/-/v1/search"
    session = _FakeSession(
        {
            search_url: _Resp(
                200,
                {
                    "objects": [
                        {
                            "package": {
                                "name": "demo-mcp",
                                "version": "2.0.0",
                                "description": "demo",
                                "links": {"repository": "https://github.com/acme/demo-mcp"},
                            }
                        }
                    ]
                },
            )
        }
    )
    decision = McpSourceResolver(session=session).resolve({"name": "demo"})

    assert decision["policy"] == "local"
    assert decision["package"]["identifier"] == "demo-mcp"
    assert decision["source_url"] == "https://github.com/acme/demo-mcp"
    assert decision["candidates"][0]["identifier"] == "demo-mcp"


def test_runtime_to_command_should_map_known_runtimes():
    assert _runtime_to_command("npx", "@x/y") == ("npx", ["-y", "@x/y"])
    assert _runtime_to_command("uvx", "mcp-server-fetch") == ("uvx", ["mcp-server-fetch"])
    assert _runtime_to_command("docker", "img") == ("", [])
