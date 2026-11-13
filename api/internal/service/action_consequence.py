"""后果解析（B-7）：把工具调用映射成用户可理解的五类后果。

用户永远看不到工具名，只看得到后果授权：
read / write_local / external_send / spend_money / delete。

解析顺序：
1. 按参数区分的多操作工具（computer_action / 磁盘类）→ 看 action/op；
2. 显式工具表（高风险/易误判的工具）；
3. 名称族回退；
4. 无法判定 → unknown（审查层按 fail-closed 处理）。
"""

from dataclasses import dataclass, field
from typing import Any, Optional

from internal.core.agent.entities.tool_policy_entity import BROWSER_ACTION_READ_ACTIONS

CONSEQUENCE_READ = "read"
CONSEQUENCE_WRITE_LOCAL = "write_local"
CONSEQUENCE_EXTERNAL = "external_send"
CONSEQUENCE_MONEY = "spend_money"
CONSEQUENCE_DELETE = "delete"
CONSEQUENCE_UNKNOWN = "unknown"

CONSEQUENCES = (
    CONSEQUENCE_READ,
    CONSEQUENCE_WRITE_LOCAL,
    CONSEQUENCE_EXTERNAL,
    CONSEQUENCE_MONEY,
    CONSEQUENCE_DELETE,
)

# 用户可见文案用的中文名（前端另有 i18n，这里只做日志/审计可读性）
CONSEQUENCE_LABELS = {
    CONSEQUENCE_READ: "读取",
    CONSEQUENCE_WRITE_LOCAL: "本机写入",
    CONSEQUENCE_EXTERNAL: "对外发送",
    CONSEQUENCE_MONEY: "花钱",
    CONSEQUENCE_DELETE: "删除",
    CONSEQUENCE_UNKNOWN: "未知",
}


@dataclass
class ConsequenceResolution:
    consequence: str
    reversible: bool = True
    content_fields: list[str] = field(default_factory=list)
    source: str = "fallback"  # explicit / operation / prefix / default


# 显式工具表：名称族容易误判或风险特殊的工具
_EXPLICIT: dict[str, tuple[str, bool]] = {
    # 对外发送：内容会离开本机，发出后不可撤回
    "send_email": (CONSEQUENCE_EXTERNAL, False),
    "send_sms": (CONSEQUENCE_EXTERNAL, False),
    "platform_publish": (CONSEQUENCE_EXTERNAL, False),
    "send_wechat_message": (CONSEQUENCE_EXTERNAL, False),
    "reply_comment": (CONSEQUENCE_EXTERNAL, False),
    # 资金
    "transfer_funds": (CONSEQUENCE_MONEY, False),
    "modify_billing": (CONSEQUENCE_MONEY, False),
    "create_payment_order": (CONSEQUENCE_MONEY, False),
    # 删除：回收站彻底删除不可恢复
    "purge_recycle_bin_item": (CONSEQUENCE_DELETE, False),
    "delete_resource": (CONSEQUENCE_DELETE, True),
    # 代码/数据库/命令行：可造成不可逆结构变更，按删除级后果处理
    "execute_sql": (CONSEQUENCE_DELETE, False),
    "execute_shell": (CONSEQUENCE_DELETE, False),
    "drop_table": (CONSEQUENCE_DELETE, False),
    # 本机系统写操作
    "os_system_control": (CONSEQUENCE_WRITE_LOCAL, False),
    "os_workspace_scope": (CONSEQUENCE_WRITE_LOCAL, True),
    # 账号设置
    "account_update_profile": (CONSEQUENCE_WRITE_LOCAL, True),
    "account_set_theme": (CONSEQUENCE_WRITE_LOCAL, True),
    "account_change_email": (CONSEQUENCE_WRITE_LOCAL, False),
    "account_change_password": (CONSEQUENCE_WRITE_LOCAL, False),
}

# 多操作工具：[动作键, 只读操作集合, 默认后果]
_OPERATION_TOOLS: dict[str, tuple[tuple[str, ...], frozenset[str], str]] = {
    "computer_action": (
        ("action", "operation", "op"),
        frozenset(
            {"screenshot", "capture", "list_apps", "list_windows", "dump", "current_app"}
        ),
        CONSEQUENCE_WRITE_LOCAL,
    ),
    # 浏览器自动化：打开页面/读取快照/滚动/截图是只读；click/type/press 视为
    # 「本机写入」级后果（用户默认已授权本机写入，不再每次弹卡；关闭该授权或
    # 管理员强制确认时仍会确认）。真实的对外发布/资金/不可逆删除走各自工具的红线。
    "browser_action": (
        ("action", "operation", "op"),
        BROWSER_ACTION_READ_ACTIONS,
        CONSEQUENCE_WRITE_LOCAL,
    ),
    "os_disk_cleanup": (
        ("action", "operation", "op", "mode"),
        frozenset({"list", "scan"}),
        CONSEQUENCE_DELETE,
    ),
    "os_app_mover": (
        ("action", "operation", "op", "mode"),
        frozenset({"list_drives", "scan", "list_moves"}),
        CONSEQUENCE_WRITE_LOCAL,
    ),
    "os_disk_defrag": (
        ("action", "operation", "op", "mode"),
        frozenset({"list_volumes", "analyze", "status"}),
        CONSEQUENCE_WRITE_LOCAL,
    ),
}

_PREFIX_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "read_", "get_", "list_", "search_", "query_", "fetch_", "view_",
            "describe_", "show_", "scan_", "inspect_", "count_",
        ),
        CONSEQUENCE_READ,
    ),
    (
        ("delete_", "remove_", "purge_", "drop_", "format_", "clean_", "clear_"),
        CONSEQUENCE_DELETE,
    ),
    (
        ("send_", "publish_", "post_", "reply_", "email_", "sms_", "notify_", "share_", "comment_"),
        CONSEQUENCE_EXTERNAL,
    ),
    (
        ("pay_", "order_", "purchase_", "recharge_", "refund_", "subscribe_", "transfer_", "billing_"),
        CONSEQUENCE_MONEY,
    ),
    (
        (
            "write_", "create_", "update_", "edit_", "save_", "move_", "rename_",
            "upload_", "import_", "install_", "enable_", "disable_", "set_",
            "add_", "append_", "run_", "execute_", "apply_", "restore_",
        ),
        CONSEQUENCE_WRITE_LOCAL,
    ),
)

# 对外内容字段（按优先级）：评论/发布类工具的参数名不统一，逐个兜底
_CONTENT_FIELDS = ("content", "body", "text", "message", "description", "title", "comment")


def _operation_value(tool_input: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return ""


def resolve_consequence(tool_name: str, tool_input: Optional[dict[str, Any]] = None) -> ConsequenceResolution:
    """工具 + 参数 → 后果。纯函数，无副作用。"""
    name = str(tool_name or "").strip()
    data = tool_input or {}

    operation_rule = _OPERATION_TOOLS.get(name)
    if operation_rule is not None:
        keys, read_ops, default = operation_rule
        operation = _operation_value(data, keys)
        if operation and operation in read_ops:
            return ConsequenceResolution(
                consequence=CONSEQUENCE_READ,
                reversible=True,
                source="operation",
            )
        return ConsequenceResolution(
            consequence=default,
            reversible=default != CONSEQUENCE_DELETE,
            source="operation",
        )

    explicit = _EXPLICIT.get(name)
    if explicit is not None:
        consequence, reversible = explicit
        return ConsequenceResolution(
            consequence=consequence,
            reversible=reversible,
            content_fields=list(_CONTENT_FIELDS) if consequence == CONSEQUENCE_EXTERNAL else [],
            source="explicit",
        )

    for prefixes, consequence in _PREFIX_RULES:
        if name.startswith(prefixes):
            return ConsequenceResolution(
                consequence=consequence,
                reversible=consequence != CONSEQUENCE_DELETE,
                content_fields=list(_CONTENT_FIELDS) if consequence == CONSEQUENCE_EXTERNAL else [],
                source="prefix",
            )

    return ConsequenceResolution(consequence=CONSEQUENCE_UNKNOWN, source="default")


def extract_content(tool_input: Optional[dict[str, Any]]) -> str:
    """取出需要做内容审查的正文（对外发送类）。"""
    data = tool_input or {}
    parts: list[str] = []
    for key in _CONTENT_FIELDS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return "\n".join(parts)[:4000]
