"""审计语义标签的单一权威：新增 action/resource 不允许裸奔英文。

`RESOURCE_SNAPSHOT` / `ACTION_SNAPSHOT` 是 2026-11-29 从 `audit_log` 表
distinct 盘点出的实际枚举值。新增枚举若未补映射，本测试直接失败——
把「前端漏映射」提前成 CI 红灯，而不是等用户截图反馈。
"""

from __future__ import annotations

from internal.service.audit_labels import (
    action_label,
    is_action_covered,
    is_resource_covered,
    resource_label,
)

RESOURCE_SNAPSHOT = [
    "admin_user", "agent_draft", "agent_proposal", "app", "audit", "billing_config",
    "builtin_tool", "customer_user", "distribution_relation", "failed_run",
    # 2026-12-05 补：`audit_log.resource_type='cli'` 已在生产数据里出现
    # （CLI 工具创建/删除会写审计），但本快照按 2026-11-29 时点手写、未收录，
    # 于是守卫全绿而用户面显示「其他资源（cli）」。补进来防止再次脱节。
    "cli",
    "mcp", "memory", "payment_provider_config", "plan", "purchase_order",
    "return_request", "role", "routing_log", "schedule_task", "skill", "storage_file",
    "system_knowledge", "tool", "tool_acquisition_proposal", "tool_governance_policy",
    "tool_proposal", "upload_file", "withdrawal_request", "workflow", "workflow_version",
]

ACTION_SNAPSHOT = [
    "admin_agent.app.list", "admin_agent.app.list.denied", "admin_agent.audit.list",
    "admin_agent.audit.overview", "admin_agent.builtin_tool.list",
    "admin_agent.builtin_tool.list.denied", "admin_agent.builtin_tool.update_enabled",
    "admin_agent.builtin_tool.update_enabled.denied",
    "admin_agent.builtin_tool.update_enabled.drafted", "admin_agent.memory.stats",
    "admin_agent.routing_log.list", "admin_agent.schedule_task.create",
    "admin_agent.schedule_task.create.drafted", "admin_agent.schedule_task.create.invalid",
    "admin_agent.schedule_task.list", "admin_agent.schedule_task.list.denied",
    "admin_agent.workflow.list", "admin_workspace.agent_draft.reject",
    "admin_workspace.agent_proposal.reject", "admin_workspace.failed_run.dismiss",
    "admin_workspace.tool_proposal.reject", "admin_workspace.workflow_version.reject",
    "agent_evolution_published", "agent_evolution_retired", "agent_proposal_approve",
    "agent_proposal_reject", "app_publish", "bind_superior", "cancel", "cli.create",
    "cli.delete", "close_order", "confirm", "create", "delete", "disable", "enable",
    "mcp.create", "mcp.delete", "mcp.import_json", "mcp.import_url", "mcp.publish",
    "mcp.sync", "mcp.update", "payment_config_enabled", "recycle_auto_purge",
    "recycle_oversize_purge", "refund_approve", "refund_reject", "reset_password",
    "revoke_admin_sessions", "revoke_sessions", "set_status", "skill.sync",
    "storage.file_delete", "tool_acquisition.apply", "tool_acquisition.approve",
    "tool_governance.create", "tool_governance.update", "tool_invocation",
    "tool_lifecycle.low_success_rate", "tool_lifecycle.sweep_summary",
    "unbind_superior", "update", "upsert", "withdraw_approve",
]


def test_all_known_resources_covered():
    missing = [item for item in RESOURCE_SNAPSHOT if not is_resource_covered(item)]
    assert missing == []
    for item in RESOURCE_SNAPSHOT:
        label = resource_label(item)
        assert "其他资源" not in label, f"{item} 走了兜底：{label}"


def test_all_known_actions_covered():
    missing = [item for item in ACTION_SNAPSHOT if not is_action_covered(item)]
    assert missing == []
    for item in ACTION_SNAPSHOT:
        label = action_label(item)
        assert "其他操作" not in label, f"{item} 走了兜底：{label}"
        assert any("\u4e00" <= ch <= "\u9fff" for ch in label), label


def test_known_actions_and_composites():
    assert action_label("tool_invocation.memory_add") == "工具调用 · 记住这件事"
    assert action_label("tool_invocation.media_memory_read") == "工具调用 · 查看媒体记忆"
    assert action_label("audit.overview") == "审计 · 概览"
    assert action_label("tool_lifecycle.sweep_summary") == "工具生命周期 · 清扫汇总"
    assert action_label("mcp.sync") == "MCP · 同步"
    assert (
        action_label("admin_agent.builtin_tool.update_enabled.denied")
        == "管理端 Agent · 内置工具 · 更新启用状态 · 已拒绝"
    )


def test_tool_label_from_registry_wins():
    assert action_label("tool_invocation.unknown_tool", "登记后的名字") == "工具调用 · 登记后的名字"


def test_unknown_action_never_returns_raw_english():
    for raw in ("some_new_action", "brand_new.thing", "tool_lifecycle.brand_new"):
        label = action_label(raw)
        assert label != raw
        assert any("\u4e00" <= ch <= "\u9fff" for ch in label), label
