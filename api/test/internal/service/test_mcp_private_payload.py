"""回归守卫：私有 MCP 供应商 payload 不能假设 ORM 对象带有不存在的 tool_schema 字段。"""

from types import SimpleNamespace
from uuid import uuid4

from internal.model.mcp import McpProvider
from internal.service.mcp_service import McpService


def _service() -> McpService:
    return McpService(
        db=SimpleNamespace(auto_commit=lambda: None),
        mcp_provider_manager=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )


def test_build_private_provider_payload_without_tool_schema_attr():
    provider = McpProvider(
        id=uuid4(),
        name="demo",
        label="Demo",
        icon="",
        description="d",
        category="",
        transport="streamable_http",
        url="https://x/mcp",
        command="",
        headers=[],
        tool_names=[],
        args=[],
        env={},
        timeout_seconds=30,
        source_type="custom",
        source_key="",
        source_url="",
        is_public=False,
        task_keywords=[],
    )
    assert not hasattr(provider, "tool_schema")

    payload = _service()._build_private_provider_payload(provider)

    assert payload["tool_schema"] == {}
