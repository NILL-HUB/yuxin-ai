"""工具来源类型（SOURCE_TYPES）一致性守卫。

来源类型在 schema 与 service 两处重复定义，极易漂移；同时守卫「cli 已下线」——
CLI 工具来源（source_type=cli）于 2026-12-04 下线（零调用、零用户入口，
能力由 builtin / MCP / API 工具覆盖），不得再被加回。
"""

from __future__ import annotations


def test_cli_source_type_removed():
    """cli 已下线：schema / service / 枚举 / 子池四处都不得再出现。"""
    from internal.entity.tool_inventory_entity import ToolSourceType
    from internal.entity.tool_pool_entity import BUILTIN_TOOL_SUB_POOLS
    from internal.schema.admin_tool_governance_schema import SOURCE_TYPES as SCHEMA_TYPES
    from internal.service.admin_tool_governance_service import SOURCE_TYPES as SERVICE_TYPES

    assert "cli" not in SCHEMA_TYPES
    assert "cli" not in SERVICE_TYPES
    assert "cli" not in {item.value for item in ToolSourceType}
    assert "cli" not in {pool["name"] for pool in BUILTIN_TOOL_SUB_POOLS}


def test_source_types_stay_in_sync():
    from internal.schema.admin_tool_governance_schema import SOURCE_TYPES as SCHEMA_TYPES
    from internal.service.admin_tool_governance_service import SOURCE_TYPES as SERVICE_TYPES

    # 两处重复定义必须一致，防止只改一侧造成治理页与校验行为漂移
    assert SCHEMA_TYPES == SERVICE_TYPES
