"""MCP Streamable HTTP 握手测试。

规范（2025-03-26 / 2025-06-18）要求客户端在 `tools/list` / `tools/call` 之前先发
`initialize`，并用响应头里的 `Mcp-Session-Id` 标识会话。历史实现直接发 `tools/list`，
规范严格的服务端（如魔搭 MCP 广场）返回 400：
`request without mcp-session-id header should be mcp initialize request`。

本文件锁定三条行为：
1. HTTP transport 必须先 initialize，后续请求带 Mcp-Session-Id 并复用会话；
2. 服务端不返回 session 时回退裸 JSON-RPC（兼容早期 MCP 实现），且不重复握手；
3. 会话过期（400/404 且提示 session）时失效缓存、重新握手并重试一次。
"""
import json

import pytest
import requests

from internal.core.tools.mcp_tools.providers import mcp_tool_factory as factory_module
from internal.core.tools.mcp_tools.providers.mcp_tool_factory import McpToolFactory
from internal.service.tool_credential_encryptor import encrypt_headers


class _Resp:
    def __init__(self, payload, *, status_code=200, headers=None):
        self.text = "" if payload is None else json.dumps(payload, ensure_ascii=False)
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")


class _Session:
    def __init__(self, handler):
        self.handler = handler
        self.trust_env = True

    def post(self, url, json, headers, timeout):
        return self.handler(url, json, headers, timeout)


def _binding(**overrides):
    return {
        "name": "modelscope_mcp",
        "description": "",
        "transport": "streamable_http",
        "url": "https://mcp.example.com/mcp",
        "enabled": True,
        "headers": encrypt_headers([{"key": "Authorization", "value": "Bearer token"}]),
        "tool_names": [],
        "timeout_seconds": 15,
        "args": [],
        "env": {},
    } | overrides


@pytest.fixture(autouse=True)
def _clear_session_cache():
    factory_module._clear_http_session_cache()
    # `_get_session` 是 lru_cache 的共享 requests.Session，不清会让后一个测试
    # 继续用前一个测试的假 session（monkeypatch 失效）
    McpToolFactory._get_session.cache_clear()
    yield
    factory_module._clear_http_session_cache()
    McpToolFactory._get_session.cache_clear()


def test_streamable_http_should_initialize_and_reuse_session(monkeypatch):
    calls = []

    def _post(url, json, headers, timeout):
        method = json.get("method")
        calls.append({"method": method, "headers": dict(headers)})
        if method == "initialize":
            assert "Mcp-Session-Id" not in headers
            return _Resp(
                {
                    "jsonrpc": "2.0",
                    "id": json.get("id"),
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mind-map-mcp", "version": "1.9.4"},
                    },
                },
                headers={"Mcp-Session-Id": "sess-42"},
            )
        if method == "notifications/initialized":
            return _Resp(None, status_code=202)
        if method == "tools/list":
            assert headers.get("Mcp-Session-Id") == "sess-42"
            assert headers.get("MCP-Protocol-Version") == "2025-03-26"
            return _Resp(
                {
                    "jsonrpc": "2.0",
                    "id": json.get("id"),
                    "result": {"tools": [{"name": "mind_map", "description": "生成脑图"}]},
                }
            )
        raise AssertionError(f"unexpected method: {method}")

    monkeypatch.setattr(
        "internal.core.tools.mcp_tools.providers.mcp_tool_factory.requests.Session",
        lambda: _Session(_post),
    )

    factory = McpToolFactory()
    # 同一 binding（生产里来自 DB，密文 headers 稳定）才命中会话缓存
    binding = _binding()
    tools = factory._list_remote_tools(binding)
    assert [tool["name"] for tool in tools] == ["mind_map"]

    # 第二次调用复用会话：不再 initialize，只发 tools/list
    tools_again = factory._list_remote_tools(binding)
    assert [tool["name"] for tool in tools_again] == ["mind_map"]
    assert [call["method"] for call in calls] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/list",
    ]


def test_streamable_http_should_fall_back_when_server_has_no_session(monkeypatch):
    calls = []

    def _post(url, json, headers, timeout):
        method = json.get("method")
        calls.append(method)
        if method == "initialize":
            # 早期实现：不认 initialize，但返回 200 且无 session 头
            return _Resp({"jsonrpc": "2.0", "id": json.get("id"), "result": {}})
        if method == "tools/list":
            assert "Mcp-Session-Id" not in headers
            return _Resp(
                {
                    "jsonrpc": "2.0",
                    "id": json.get("id"),
                    "result": {"tools": [{"name": "echo", "description": "回显"}]},
                }
            )
        raise AssertionError(f"unexpected method: {method}")

    monkeypatch.setattr(
        "internal.core.tools.mcp_tools.providers.mcp_tool_factory.requests.Session",
        lambda: _Session(_post),
    )

    factory = McpToolFactory()
    binding = _binding()
    assert [tool["name"] for tool in factory._list_remote_tools(binding)] == ["echo"]
    assert [tool["name"] for tool in factory._list_remote_tools(binding)] == ["echo"]
    # 无会话模式的判定结果被缓存：只握手一次
    assert calls == ["initialize", "tools/list", "tools/list"]


def test_streamable_http_should_rehandshake_and_retry_on_expired_session(monkeypatch):
    calls = []

    def _post(url, json, headers, timeout):
        method = json.get("method")
        calls.append({"method": method, "session": headers.get("Mcp-Session-Id")})
        if method == "initialize":
            session = "sess-new" if len([c for c in calls if c["method"] == "initialize"]) > 1 else "sess-old"
            return _Resp(
                {
                    "jsonrpc": "2.0",
                    "id": json.get("id"),
                    "result": {"protocolVersion": "2025-06-18"},
                },
                headers={"Mcp-Session-Id": session},
            )
        if method == "notifications/initialized":
            return _Resp(None, status_code=202)
        if method == "tools/list":
            if headers.get("Mcp-Session-Id") == "sess-old":
                return _Resp(
                    {
                        "Code": "InvalidArgument",
                        "Message": "request without mcp-session-id header should be mcp initialize request",
                    },
                    status_code=400,
                )
            return _Resp(
                {
                    "jsonrpc": "2.0",
                    "id": json.get("id"),
                    "result": {"tools": [{"name": "mind_map"}]},
                }
            )
        raise AssertionError(f"unexpected method: {method}")

    monkeypatch.setattr(
        "internal.core.tools.mcp_tools.providers.mcp_tool_factory.requests.Session",
        lambda: _Session(_post),
    )

    factory = McpToolFactory()
    tools = factory._list_remote_tools(_binding())
    assert [tool["name"] for tool in tools] == ["mind_map"]
    assert [call["method"] for call in calls] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]
    assert calls[-1]["session"] == "sess-new"
