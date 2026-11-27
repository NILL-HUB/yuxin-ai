"""魔搭按需检索服务单测（MCP + Skills 归一化、缓存、降级）。"""

from __future__ import annotations

from internal.service import external_tool_search_service as module
from internal.service.external_tool_search_service import ExternalToolSearchService


class _Resp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _mcp_payload() -> dict:
    return {
        "Code": 200,
        "Data": {
            "McpServer": {
                "McpServers": [
                {
                    "Id": 288,
                    "Name": "fetch",
                    "ChineseName": "Fetch网页内容抓取",
                    "AbstractCN": "抓取网页并转 markdown",
                    "Abstract": "fetch web pages",
                    "Hosted": True,
                    "DeployedUrl": "https://example.com/mcp",
                    "DeployedUrlTransportType": "streamableHttp",
                    "Category": ["browser-automation"],
                    "License": "MIT",
                    "FromSiteUrl": "https://github.com/modelcontextprotocol/servers",
                    "CallVolume": 42,
                    "EnvSchema": {"properties": {}, "required": []},
                }
                ],
            },
        },
    }


def _skill_payload() -> dict:
    return {
        "Code": 200,
        "Data": {
            "SkillList": [
                {
                    "Name": "fun-denoise",
                    "Path": "iic",
                    "DisplayName": "音频降噪",
                    "Description": "智能音频降噪服务",
                    "License": "MIT",
                    "DownloadCount": 1746,
                    "L1": {"ChineseName": "开发工具"},
                }
            ]
        },
    }


def _reset_cache() -> None:
    module._CACHE.clear()


def test_search_mcp_should_normalize_fields(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(module.requests, "put", lambda *a, **k: _Resp(200, _mcp_payload()))

    rows = ExternalToolSearchService().search(kind="mcp", query="网页抓取")

    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "mcp"
    assert row["external_id"] == "modelscope:mcp:288"
    assert row["title"] == "Fetch网页内容抓取"
    assert row["transport_kind"] == "remote"
    assert row["transport_spec"]["remotes"][0]["type"] == "streamable_http"
    assert row["transport_spec"]["remotes"][0]["url"] == "https://example.com/mcp"
    assert row["risk_hints"]["requires_credentials"] is False
    assert row["risk_hints"]["reference_only"] is False


def test_search_skill_should_normalize_fields(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(module.requests, "put", lambda *a, **k: _Resp(200, _skill_payload()))

    rows = ExternalToolSearchService().search(kind="skill", query="音频降噪")

    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "skill"
    assert row["external_id"] == "modelscope:skill:iic/fun-denoise"
    assert row["title"] == "音频降噪"
    assert row["transport_kind"] == "skill"
    assert row["transport_spec"]["git_url"].endswith("iic/fun-denoise.git")
    assert row["has_scripts"] is None


def test_search_should_use_cache_within_ttl(monkeypatch):
    _reset_cache()
    calls = []

    def _fake_put(*args, **kwargs):
        calls.append(kwargs)
        return _Resp(200, _mcp_payload())

    monkeypatch.setattr(module.requests, "put", _fake_put)
    service = ExternalToolSearchService()
    service.search(kind="mcp", query="缓存词")
    service.search(kind="mcp", query="缓存词")

    assert len(calls) == 1


def test_search_should_degrade_to_empty_on_error(monkeypatch):
    _reset_cache()

    def _boom(*args, **kwargs):
        raise RuntimeError("timeout")

    monkeypatch.setattr(module.requests, "put", _boom)

    assert ExternalToolSearchService().search(kind="mcp", query="断网词") == []


def test_unknown_kind_should_raise():
    try:
        ExternalToolSearchService().search(kind="workflow", query="x")
    except ValueError as exc:
        assert "mcp/skill" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应拒绝非法 kind")
