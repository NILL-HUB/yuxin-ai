from __future__ import annotations

from pydantic import BaseModel, Field


DATASET_RETRIEVAL_TOOL_NAME = "dataset_retrieval"
KNOWLEDGE_RETRIEVAL_TOOL_NAME = "search_knowledge_base"

_DEFAULT_HARD_FAIL_TOOL_NAMES = (
    # 通用图片生成/编辑（方案 C，2026-12-02）：取代 qwen_image_text_to_image /
    # qwen_image_edit / qwen_image_edit_2509 / siliconflow_kolors_* / stability_*。
    # 保留 hard-fail 语义：图片生成失败时不得让 Agent 用文字/代码凑答案。
    "image_generate",
)
_DEFAULT_TOOL_ALIAS_SYNONYMS = {
    "recall_dataset": KNOWLEDGE_RETRIEVAL_TOOL_NAME,
    "dataset_retrieval": KNOWLEDGE_RETRIEVAL_TOOL_NAME,
}
_DEFAULT_IMAGE_RESULT_TOOL_NAMES = (*_DEFAULT_HARD_FAIL_TOOL_NAMES, "computer_action")
_DEFAULT_HIGH_RISK_TOOL_NAMES = (
    "send_email",
    "send_sms",
    "execute_sql",
    "deploy_application",
    "delete_resource",
    "modify_billing",
    "transfer_funds",
    # 会话工作区授权申请：安全根之外的目录必须经用户显式批准
    "os_workspace_scope",
    # 本机系统写操作：终止进程 / 注册表写入与删除（不可恢复）
    "os_system_control",
    # 按需提权（2026-12-03）：会弹出 Windows UAC 授权框，每次都要用户主动同意
    "os_elevated",
    # 本机磁盘清理：clean 为永久删除（scan/list 只读观察，见 requires_confirmation 豁免）
    "os_disk_cleanup",
    # 对外发布（内容会公开到平台、账号风险由用户承担）：高风险
    "platform_publish",
    # 平台回收站彻底删除：不可恢复且立即释放云端容量（每次调用都必须确认）
    "purge_recycle_bin_item",
    # 账号凭据变更：改邮箱/密码不可回滚，必须每次确认
    "account_change_email",
    "account_change_password",
    # 记忆删除：Agent 主动遗忘不可逆；确认卡比自然语言「确认」可靠（2026-11-03）
    "memory_remove",
)

# 中风险工具：按入参分档确认，且由 ActionReviewService 按「后果授权」决定是否
# 真正打断用户。默认用户已授权本机写入，因此这些工具通常直接执行；仅当用户关闭
# 本机写入授权、或管理员强制确认时才弹 medium 确认卡。
# 2026-10-31 从 high 降为 medium：隔离沙箱代码、GUI 操作、可回滚软件搬家、
# 非破坏性磁盘整理——它们的共同点是可撤销/被隔离，不应每次按不可逆操作拦。
_DEFAULT_MEDIUM_RISK_TOOL_NAMES = (
    "browser_action",
    "computer_action",
    "execute_code",
    "os_app_mover",
    "os_disk_defrag",
    # 会员常驻工作区（P1，2026-12-10）：命令/文件写入只影响该会员自己的隔离容器，
    # 不进宿主；读类动作在 requires_confirmation 里免确认。
    "host_workspace",
)

# browser_action 的只读动作：与 action_consequence 的 read 档保持一致。
BROWSER_ACTION_READ_ACTIONS: frozenset[str] = frozenset(
    {
        "navigate",
        "snapshot",
        "scroll",
        "back",
        "get_images",
        "console",
        "screenshot",
        "wait",
        "tabs",
    }
)

# host_workspace 的只读动作：看状态/读文件/列目录零写入，与文件读取同档免确认；
# exec / write_file 仍按 medium 进确认链路（由后果授权决定是否真正弹卡）。
HOST_WORKSPACE_READ_ACTIONS: frozenset[str] = frozenset(
    {"status", "read_file", "list_files"}
)

# 每次调用都必须用户确认的工具（不受「轮内已授权列表」与智能审批策略影响）：
# 授权申请是不可复用的安全决策，批准目录 A 不等于批准目录 B；
# 系统写操作同理——同意杀 A 进程不等于同意杀 B 进程，同意写键 A 不等于写键 B。
_DEFAULT_ALWAYS_CONFIRM_TOOL_NAMES = (
    "os_workspace_scope",
    "os_system_control",
    # 按需提权（2026-12-03）：UAC 的语义就是每次询问。不做「记住授权」缓存——
    # 缓存一个高权限授权比让用户点两次更危险。
    "os_elevated",
    # 搬家会移动程序目录并重建 junction（虽可回滚，但失败可能让程序暂时不可用）：
    # 低频、高影响，scan/list 只读观察仍免确认，move/rollback 每次确认。
    "os_app_mover",
    # 发布是**对外可见且不可撤回**的动作：每次都必须用户确认
    # （同意发 A 条不等于同意发 B 条，与目录授权同源）
    "platform_publish",
    "purge_recycle_bin_item",
    # 账号凭据变更：同意改 A 个密码不等于同意改 B 个密码，不能靠轮内授权复用
    "account_change_email",
    "account_change_password",
    # 记忆删除：删除哪一条必须逐次确认，不能靠轮内授权复用
    "memory_remove",
)
_DEFAULT_DANGEROUS_TOOL_NAMES = (
    "drop_table",
    "format_disk",
    "execute_shell",
)

# computer_action 的纯观察动作：截图/元素树/窗口与应用列表——零写入、零焦点影响，
# 与文件读取同档（免确认）。其余 GUI 动作（click/type/press/launch_app 等）会改变
# GUI 状态，仍按高风险逐次（轮内首次）确认。
_COMPUTER_OBSERVATION_ACTIONS: frozenset[str] = frozenset(
    {"screenshot", "capture", "list_apps", "list_windows", "dump", "current_app"}
)

# 手机端敏感 GUI 动作：拨号/短信/装包/卸包/改设置/清数据。
# 这些动作可能产生资金、对外通信或不可逆影响，必须逐次人工确认（不进后果授权）。
_COMPUTER_SENSITIVE_ACTIONS: frozenset[str] = frozenset(
    {
        "dial", "call", "sms", "send_sms", "install", "install_app",
        "uninstall", "uninstall_app", "settings", "clear_data",
    }
)

# 本机磁盘类工具的纯观察动作：只读、零写入，与文件读取同档（免确认）。
# 对应的写动作（clean / move / rollback / optimize）仍按高风险逐次确认。
_DISK_TOOL_OBSERVATION_OPS: dict[str, frozenset[str]] = {
    "os_disk_cleanup": frozenset({"list", "scan"}),
    "os_app_mover": frozenset({"list_drives", "scan", "list_moves"}),
    "os_disk_defrag": frozenset({"list_volumes", "analyze", "status"}),
}


class ToolPolicy(BaseModel):
    """工具运行时策略的统一定义。"""

    dataset_retrieval_tool_name: str = DATASET_RETRIEVAL_TOOL_NAME
    hard_fail_tool_names: tuple[str, ...] = _DEFAULT_HARD_FAIL_TOOL_NAMES
    tool_alias_synonyms: dict[str, str] = Field(default_factory=lambda: dict(_DEFAULT_TOOL_ALIAS_SYNONYMS))
    image_result_tool_names: tuple[str, ...] = _DEFAULT_IMAGE_RESULT_TOOL_NAMES
    high_risk_tool_names: tuple[str, ...] = _DEFAULT_HIGH_RISK_TOOL_NAMES
    medium_risk_tool_names: tuple[str, ...] = _DEFAULT_MEDIUM_RISK_TOOL_NAMES
    dangerous_tool_names: tuple[str, ...] = _DEFAULT_DANGEROUS_TOOL_NAMES
    always_confirm_tool_names: tuple[str, ...] = _DEFAULT_ALWAYS_CONFIRM_TOOL_NAMES

    @staticmethod
    def _normalize_tool_name(tool_name: str | None) -> str:
        return str(tool_name or "").strip()

    def resolve_tool_name(self, tool_name: str | None) -> str:
        normalized = self._normalize_tool_name(tool_name)
        if not normalized:
            return ""
        return self.tool_alias_synonyms.get(normalized, normalized)

    def is_hard_fail_tool(self, tool_name: str | None) -> bool:
        normalized = self._normalize_tool_name(tool_name)
        return bool(normalized and normalized in self.hard_fail_tool_names)

    def is_image_result_tool(self, tool_name: str | None) -> bool:
        normalized = self._normalize_tool_name(tool_name)
        return bool(normalized and normalized in self.image_result_tool_names)

    def is_dangerous_tool(self, tool_name: str | None) -> bool:
        normalized = self._normalize_tool_name(tool_name)
        return bool(normalized and normalized in self.dangerous_tool_names)

    def is_high_risk_tool(self, tool_name: str | None) -> bool:
        normalized = self._normalize_tool_name(tool_name)
        if not normalized:
            return False
        # 工作流组件（wf_ 前缀）内部可调用工具/代码/网络节点，按高风险处理：
        # 每次调用都走确认链路，用户可在确认卡上选择授权（未知后果不可永久授权）。
        if normalized.startswith("wf_"):
            return True
        return normalized in self.high_risk_tool_names

    def is_medium_risk_tool(self, tool_name: str | None) -> bool:
        normalized = self._normalize_tool_name(tool_name)
        return bool(normalized and normalized in self.medium_risk_tool_names)

    def risk_level_for(self, tool_name: str | None, tool_input: dict | None = None) -> str:
        """确认卡展示的风险等级（与是否需要确认分开：medium 也可能需要一次确认）。"""
        normalized = self._normalize_tool_name(tool_name)
        if normalized in {"send_email", "send_sms"}:
            return "sensitive"
        # 管理端可把 browser_action 强制升级为 high（tool_policy_resolver 会并入
        # high_risk_tool_names），此时确认卡必须如实显示高风险。
        if self.is_high_risk_tool(normalized):
            return "high"
        if self.is_medium_risk_tool(normalized):
            return "medium"
        return "high"

    def always_requires_confirmation(self, tool_name: str | None) -> bool:
        """每次调用都必须用户确认（不受轮内已授权列表/智能审批影响）。

        用于授权申请类工具：批准一次目录 A 不能顺带放行目录 B。
        """
        normalized = self._normalize_tool_name(tool_name)
        return bool(normalized and normalized in self.always_confirm_tool_names)

    def requires_confirmation(self, tool_name: str | None, tool_input: dict | None = None) -> bool:
        """本次工具调用是否需要用户确认（比 is_high_risk_tool 更细：按入参分档）。

        分档：
        - 高风险工具：进入确认链路；computer_action 的纯观察动作与磁盘类 list/scan
          只读动作免确认（零写入、零焦点影响）。
        - 中风险工具：进入确认链路（例如 browser_action 的写动作、GUI 操作、沙箱
          代码、可回滚搬家/非破坏性整理）；最终是否真正弹卡由 ActionReviewService
          按后果授权决定，用户已授权本机写入时通常直接执行。
        - 其余工具：不进入确认链路。
        """
        normalized = self._normalize_tool_name(tool_name)
        if not (self.is_high_risk_tool(normalized) or self.is_medium_risk_tool(normalized)):
            return False

        # 纯观察动作（截图/元素树/列表/磁盘 scan/list）零写入、零焦点影响：
        # 高/中风险工具都免确认，避免 GUI/磁盘任务每一步观察都被打断。
        if normalized == "computer_action":
            actions = (tool_input or {}).get("actions") or []
            action_names = [
                str(action.get("action") or "").strip().lower()
                for action in actions
                if isinstance(action, dict)
            ]
            # 手机敏感动作（拨号/短信/安装/卸载/改设置/清数据）必须确认，
            # 不能被"纯观察动作"或后果授权豁免
            if any(name in _COMPUTER_SENSITIVE_ACTIONS for name in action_names):
                return True
            if action_names and all(
                name in _COMPUTER_OBSERVATION_ACTIONS for name in action_names
            ):
                return False
        observation_ops = _DISK_TOOL_OBSERVATION_OPS.get(normalized)
        if observation_ops is not None:
            op = str((tool_input or {}).get("op") or "").strip().lower()
            if op in observation_ops:
                return False

        # browser_action 的只读动作（打开/读取/滚动/截图）不改变页面数据
        if normalized == "browser_action":
            action = str((tool_input or {}).get("action") or "").strip().lower()
            return action not in BROWSER_ACTION_READ_ACTIONS
        # host_workspace 的只读动作（状态/读文件/列目录）同理
        if normalized == "host_workspace":
            action = str((tool_input or {}).get("action") or "").strip().lower()
            return action not in HOST_WORKSPACE_READ_ACTIONS
        return True
