from internal.entity.runtime_tool_entity import RuntimeToolDescriptor


def test_runtime_tool_descriptor_should_normalize_defaults_and_audit_context():
    descriptor = RuntimeToolDescriptor.from_candidate(
        {
            "id": "provider-1:search_docs",
            "name": "search_docs",
            "description": "Search docs",
            "source_type": "mcp",
            "provider_id": "provider-1",
            "provider_name": "Docs MCP",
            "inputs": [{"name": "query", "type": "str", "required": True}],
            "metadata": {
                "tool_pool": "mcp",
                "risk_level": "safe",
                "permission_scope": "public",
                "cost_level": "low",
                "health_status": "healthy",
            },
        },
        runtime_name="mcp__provider_1__search_docs",
        mount_reason="matches document search task",
    )

    assert descriptor.tool_id == "provider-1:search_docs"
    assert descriptor.runtime_name == "mcp__provider_1__search_docs"
    assert descriptor.source_type == "mcp"
    assert descriptor.input_schema == [{"name": "query", "type": "str", "required": True}]
    assert descriptor.audit_context == {
        "tool_id": "provider-1:search_docs",
        "runtime_name": "mcp__provider_1__search_docs",
        "source_type": "mcp",
        "provider_id": "provider-1",
        "provider_name": "Docs MCP",
        "tool_pool": "mcp",
        "risk_level": "safe",
        "permission_scope": "public",
        "mount_reason": "matches document search task",
    }
