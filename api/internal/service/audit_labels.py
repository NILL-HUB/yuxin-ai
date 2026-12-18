"""审计动作/资源的中文标签（单一权威，2026-11-29）。

为什么需要
----------
审计页此前由前端维护一张 i18n 映射表 + 语义字典兜底：每新增一个 action
（如 tool_invocation.memory_add、audit.overview、tool_lifecycle.sweep_summary）
就漏一次，页面上直接裸奔英文。审计数据由后端产生，**标签也必须由后端生成**，
前端只渲染 —— 这样新增动作只需改这里一处。

覆盖约定
--------
本文件的字典按 `audit_log` 表实际出现的枚举值盘点后补齐（2026-11-29 快照）。
`api/scripts/audit_label_coverage.py` 会对比库内 distinct 值与映射表，报告
未覆盖项；`test_audit_labels.py` 用快照守卫，新增枚举漏映射会直接失败。

兜底原则
--------
任何未知 action/resource **绝不返回裸英文**：未知动作统一变成
「其他操作（原值）」/「{已知前缀} · 其他操作（后缀）」，未知资源变
「其他资源（原值）」，保证页面永远是中文可读文本。
"""

from __future__ import annotations

# 资源类型（resource_type）→ 中文
RESOURCE_LABELS: dict[str, str] = {
    "tool": "工具",
    "builtin_tool": "内置工具",
    "tool_governance_policy": "工具治理策略",
    "tool_governance": "工具治理",
    "tool_lifecycle": "工具生命周期",
    "agent_host": "会员工作机",
    "agent_workspace": "会员工作区",
    "tool_acquisition_proposal": "工具获取提案",
    "tool_proposal": "工具提案",
    "agent_proposal": "Agent 提案",
    "agent_draft": "Agent 草稿",
    "mcp": "MCP",
    # CLI 资源（`source_type='cli'` 的工具，见 internal/core/agent/tool_runtime）
    # 2026-12-05 审计发现：`audit_log.resource_type` 已有 `cli` 实际数据，
    # 但此表未定义 → 用户面显示「其他资源（cli）」（英文枚举裸出）。
    # 守卫 `test_audit_labels.py::RESOURCE_SNAPSHOT` 当时也没收录该值（快照
    # 按 2026-11-29 时点手写，DB 后来产生了新枚举却没同步）——两处一并补。
    "cli": "CLI 工具",
    "audit": "审计",
    "storage": "存储",
    "storage_file": "存储文件",
    "upload_file": "上传文件",
    "knowledge_base": "知识库",
    "knowledge_document": "知识文档",
    "system_knowledge": "系统知识库",
    "account": "账号",
    "admin_user": "管理员",
    "admin_agent": "管理端 Agent",
    "admin_workspace": "管理端工作台",
    "customer_user": "客户用户",
    "order": "订单",
    "purchase_order": "购买订单",
    "return_request": "退货申请",
    "withdrawal_request": "提现申请",
    "plan": "套餐",
    "membership": "会员",
    "workflow": "工作流",
    "workflow_version": "工作流版本",
    "app": "应用",
    "model_pool": "模型池",
    "prompt": "提示词",
    "system_prompt": "系统提示词",
    "coupon": "优惠券",
    "redeem_code": "兑换码",
    "payment_config": "支付配置",
    "payment_provider_config": "支付渠道配置",
    "billing_config": "计费配置",
    "email": "邮件",
    "sms": "短信",
    "file": "文件",
    "platform": "平台",
    "credential": "凭证",
    "persona": "人格",
    "skill": "技能",
    "public_ai_feature": "公共 AI 配置",
    "global_control_config": "全局控制配置",
    "schedule_task": "定时任务",
    "routing_log": "路由日志",
    "failed_run": "失败运行",
    "distribution_relation": "分销关系",
    "memory": "记忆",
    "role": "角色",
}

# 动作（action，含点分复合串）→ 中文
ACTION_LABELS: dict[str, str] = {
    # 聚合动作（审计概览里出现的高频桶）
    "tool_invocation": "工具调用",
    # 基础动作
    "create": "创建",
    "update": "更新",
    "upsert": "更新或创建",
    "delete": "删除",
    "list": "列表查询",
    "stats": "统计",
    "probe": "探活",
    "stop": "休眠",
    "destroy": "销毁",
    "view": "查看",
    "view_plain": "查看明文",
    "overview": "概览",
    "sync": "同步",
    "publish": "发布",
    "unpublish": "下架",
    "enable": "启用",
    "disable": "停用",
    "confirm": "确认",
    "cancel": "取消",
    "approve": "审批通过",
    "reject": "驳回",
    "apply": "申请",
    "rollback": "回滚",
    "import": "导入",
    "import_json": "导入 JSON",
    "import_url": "通过 URL 导入",
    "import_mcp_json": "导入 MCP JSON",
    "export": "导出",
    "generate": "生成",
    "set_status": "设置状态",
    "update_enabled": "更新启用状态",
    "update_metadata": "更新元数据",
    "reset_password": "重置密码",
    "revoke_sessions": "吊销会话",
    "revoke_admin_sessions": "吊销管理员会话",
    "bind_superior": "绑定上级",
    "unbind_superior": "解绑上级",
    "close_order": "关闭订单",
    "withdraw_approve": "提现审批通过",
    "withdraw_reject": "提现审批驳回",
    "refund_approve": "退款审批通过",
    "refund_reject": "退款审批驳回",
    "refund_manual_complete": "退款人工完成登记",
    "file_delete": "删除文件",
    "sweep_summary": "清扫汇总",
    "low_success_rate": "低成功率告警",
    "policy_change_apply": "策略变更生效",
    "policy_change_rollback": "策略变更回滚",
    "run": "执行",
    "retry": "重试",
    "dismiss": "忽略",
    # 下划线式复合动作（历史入口直接拼串）
    "agent_evolution_published": "Agent 进化已发布",
    "agent_evolution_retired": "Agent 进化已下线",
    "agent_proposal_approve": "Agent 提案审批通过",
    "agent_proposal_reject": "Agent 提案驳回",
    "app_publish": "发布应用",
    "payment_config_enabled": "支付配置已启用",
    "recycle_auto_purge": "回收站自动清理",
    "recycle_oversize_purge": "回收站超额清理",
    # 点分复合动作（显式覆盖，避免依赖前缀拼装）
    "audit.overview": "审计 · 概览",
    "audit.list": "审计 · 列表查询",
    "mcp.create": "MCP · 创建",
    "mcp.update": "MCP · 更新",
    "mcp.delete": "MCP · 删除",
    "mcp.publish": "MCP · 发布",
    "mcp.sync": "MCP · 同步",
    "mcp.import_json": "MCP · 导入 JSON",
    "mcp.import_url": "MCP · 通过 URL 导入",
    "cli.create": "CLI · 创建",
    "cli.delete": "CLI · 删除",
    "skill.sync": "技能 · 同步",
    "storage.file_delete": "存储 · 删除文件",
    "tool_governance.create": "工具治理 · 创建",
    "tool_governance.update": "工具治理 · 更新",
    "tool_lifecycle.sweep_summary": "工具生命周期 · 清扫汇总",
    "tool_lifecycle.low_success_rate": "工具生命周期 · 低成功率告警",
    "tool_acquisition.apply": "工具获取 · 申请",
    "tool_acquisition.approve": "工具获取 · 审批通过",
    "tool_acquisition_proposal.create": "工具获取提案 · 创建",
    "agent_proposal.create": "Agent 提案 · 创建",
}

# 管理端 Agent / 工作台多段动作的结果后缀
OUTCOME_LABELS: dict[str, str] = {
    "denied": "已拒绝",
    "drafted": "已生成草稿",
    "invalid": "参数无效",
    "ok": "成功",
    "failed": "失败",
}

# 常见工具名的兜底中文（DB 的 builtin_tool.label 优先；这里只防 DB 缺失）
TOOL_NAME_LABELS: dict[str, str] = {
    "memory_add": "记住这件事",
    "memory_replace": "更新记忆",
    "memory_remove": "移除记忆",
    "media_memory_read": "查看媒体记忆",
    "todo": "任务清单",
    "write_todos": "任务清单",
    "web_search": "联网搜索",
    "browser_action": "浏览器操作",
    "vision_analyze": "图片分析",
    "video_analyze": "视频分析",
}

# 多段前缀：admin_agent.<board>.<action>[.<outcome>]
_MULTI_SEGMENT_PREFIXES = ("admin_agent", "admin_workspace")


def action_label(action: str | None, tool_label: str = "") -> str:
    """动作 → 中文标签。任何未知值都不会返回裸英文。"""
    raw = str(action or "").strip()
    if not raw:
        return "未知操作"

    # 工具调用：优先用工具注册表的展示名（tool_label），再回退常见工具名
    if raw.startswith("tool_invocation."):
        tool = raw.split(".", 1)[1]
        name = (
            str(tool_label or "").strip()
            or TOOL_NAME_LABELS.get(tool)
            or f"工具 {tool}"
        )
        return f"工具调用 · {name}"

    # 管理端 Agent / 工作台：<前缀>.<板块>.<动作>[.<结果>]
    prefix_name, _, rest = raw.partition(".")
    if prefix_name in _MULTI_SEGMENT_PREFIXES and rest:
        parts = rest.split(".")
        board = parts[0]
        act = parts[1] if len(parts) > 1 else ""
        outcome = parts[2] if len(parts) > 2 else ""
        board_label = (
            RESOURCE_LABELS.get(board) or ACTION_LABELS.get(board) or f"其他资源（{board}）"
        )
        act_label = (
            ACTION_LABELS.get(act) or (f"其他操作（{act}）" if act else "")
        )
        label = " · ".join(
            part for part in (RESOURCE_LABELS.get(prefix_name, prefix_name), board_label, act_label) if part
        )
        if outcome:
            label = f"{label} · {OUTCOME_LABELS.get(outcome, f'结果（{outcome}）')}"
        return label

    if raw in ACTION_LABELS:
        return ACTION_LABELS[raw]

    if "." in raw:
        prefix, suffix = raw.split(".", 1)
        prefix_label = RESOURCE_LABELS.get(prefix) or ACTION_LABELS.get(prefix)
        suffix_label = ACTION_LABELS.get(suffix)
        if prefix_label and suffix_label:
            return f"{prefix_label} · {suffix_label}"
        if prefix_label:
            return f"{prefix_label} · 其他操作（{suffix}）"
        if suffix_label:
            return f"其他资源（{prefix}） · {suffix_label}"

    return f"其他操作（{raw}）"


def resource_label(resource_type: str | None) -> str:
    """资源类型 → 中文标签。未知值返回「其他资源（原值）」。"""
    raw = str(resource_type or "").strip()
    if not raw:
        return "未知资源"
    return RESOURCE_LABELS.get(raw) or f"其他资源（{raw}）"


def is_action_covered(action: str | None) -> bool:
    """该动作是否有显式映射（不含兜底）——覆盖盘点脚本/守卫测试用。"""
    raw = str(action or "").strip()
    if not raw:
        return True
    if raw.startswith("tool_invocation."):
        tool = raw.split(".", 1)[1]
        return bool(tool)  # 工具名由 DB label 或兜底表解析，视为已覆盖
    prefix_name, _, rest = raw.partition(".")
    if prefix_name in _MULTI_SEGMENT_PREFIXES and rest:
        return True
    if raw in ACTION_LABELS:
        return True
    if "." in raw:
        prefix, suffix = raw.split(".", 1)
        return bool(
            (RESOURCE_LABELS.get(prefix) or ACTION_LABELS.get(prefix))
            and ACTION_LABELS.get(suffix)
        )
    return False


def is_resource_covered(resource_type: str | None) -> bool:
    raw = str(resource_type or "").strip()
    return not raw or raw in RESOURCE_LABELS
