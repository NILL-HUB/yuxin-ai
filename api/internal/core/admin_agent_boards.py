"""管理端 Agent 板块动作注册表（设计 §7.1）。

为什么单独成文件：板块动作 → 所需权限点 的映射是**授权边界**，必须能被
独立测试与静态核对。若把它写进工具实现体，就会与"执行"耦合，无法单独
审计"哪个 action 需要哪个权限点"。

核心不变式：**未声明的 (board, action) 一律拒绝**（fail closed）。
工具内部按 action 分支，若校验漏了某个 action 就会越权；显式登记制使
"新增 action 忘记声明"表现为明确报错，而不是静默放行。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ActionKind = Literal["read", "write", "delete"]


@dataclass(frozen=True)
class BoardAction:
    """一个板块动作的声明。

    Attributes:
        board: 板块标识（同时作为 automation_policy 的键）。
        action: 动作标识。
        kind: 动作类别。``delete`` 类必须走回收站（设计 §5.1）。
        permission_code: 执行该动作所需的权限点（必须在 PERMISSION_CATALOG 中）。
        description: 人类可读说明，用于工具 schema 文档与审计。
    """

    board: str
    action: str
    kind: ActionKind
    permission_code: str
    description: str = ""

    @property
    def is_write(self) -> bool:
        """是否需要按 automation_policy 分流。

        只读动作不进草稿、不需要自动化级别判定——否则「只读也要人工批准」
        会让 supervised 档的 Agent 连列表都查不了。
        """
        return self.kind in ("write", "delete")


def _a(
    board: str,
    action: str,
    kind: ActionKind,
    permission_code: str,
    description: str = "",
) -> BoardAction:
    return BoardAction(
        board=board,
        action=action,
        kind=kind,
        permission_code=permission_code,
        description=description,
    )


# 板块动作登记表。
# 约定：每个板块至少登记一个只读 action（否则 Agent 无法了解现状再动手）。
BOARD_ACTIONS: tuple[BoardAction, ...] = (
    # -------- 内置工具（P1b 端到端样板板块）--------
    _a("builtin_tool", "list", "read", "builtin_tool:read", "列出内置工具及其启停状态"),
    _a(
        "builtin_tool",
        "update_enabled",
        "write",
        "builtin_tool:update",
        "启用/停用某个内置工具",
    ),
    _a(
        "builtin_tool",
        "update_metadata",
        "write",
        "builtin_tool:update",
        "更新内置工具的标签/描述/关键词",
    ),
    # -------- 定时任务（L4：Agent 自治调度，实现无人值守自拉起）--------
    _a("schedule_task", "list", "read", "schedule_task:read", "列出平台级定时任务"),
    _a("schedule_task", "create", "write", "schedule_task:create", "创建定时任务"),
    # delete 走回收站（可恢复），故按 kind=delete 由既有分流处理
    _a(
        "schedule_task",
        "delete",
        "delete",
        "schedule_task:delete",
        "删除定时任务（进回收站可恢复）",
    ),
    # -------- 应用 / 工作流（只读：先让 Agent 能看清现状）--------
    _a("app", "list", "read", "app:read", "列出平台应用与发布状态"),
    _a("app", "get", "read", "app:read", "查看单个应用的配置与状态"),
    _a("workflow", "list", "read", "workflow:read", "列出平台工作流与发布状态"),
    _a("workflow", "get", "read", "workflow:read", "查看单个工作流的配置与状态"),
    # -------- 路由日志（只读：模型/工具选择与降级归因）--------
    # 权限点早已存在（routing_log:read）但板块此前未登记 → Agent「有权限无动作」，
    # 无法回答「模型怎么选的/降级了几次」（2026-11-20 实测 Agent 主动报障）。
    _a("routing_log", "list", "read", "routing_log:read", "列出路由日志（模型/工具选择与降级原因，可按状态/模型/时间筛选）"),
    # -------- 审计（只读：无人值守巡检的事实来源）--------
    _a("audit", "list", "read", "audit_log:read", "列出审计日志（可按动作/资源筛选）"),
    _a("audit", "overview", "read", "audit_log:read", "查看审计概览与趋势"),
    # -------- 记忆（只读：查看当前 Agent 记得什么）--------
    _a("memory", "stats", "read", "memory:read", "查看当前 Agent 的记忆规模"),
    _a("memory", "list", "read", "memory:read", "分页查看当前 Agent 的记忆片段"),
)

BOARD_IDS: tuple[str, ...] = tuple(sorted({a.board for a in BOARD_ACTIONS}))

_INDEX: dict[tuple[str, str], BoardAction] = {
    (a.board, a.action): a for a in BOARD_ACTIONS
}


def resolve_action(board: str, action: str) -> BoardAction:
    """解析 (board, action) 声明；未声明则抛 ValueError（fail closed）。

    Raises:
        ValueError: 板块或动作未登记，或参数为空。
    """
    board = str(board or "").strip()
    action = str(action or "").strip()
    if not board or not action:
        raise ValueError("board 与 action 不能为空")
    declared = _INDEX.get((board, action))
    if declared is None:
        known = sorted(a for (b, a) in _INDEX if b == board)
        if not known:
            raise ValueError(
                f"未登记的板块: {board}（已登记板块: {', '.join(BOARD_IDS)}）"
            )
        raise ValueError(
            f"板块 {board} 未登记动作 {action}（已登记: {', '.join(known)}）"
        )
    return declared


def board_ids_of(board: str) -> list[str]:
    """列出某板块已登记的全部 action（用于工具 schema 与报错提示）。"""
    board = str(board or "").strip()
    return sorted(action for (b, action) in _INDEX if b == board)


def boards() -> tuple[str, ...]:
    """全部已登记板块。"""
    return BOARD_IDS


def actions_for_permissions(effective_permissions) -> dict[str, list[str]]:
    """按生效权限筛出「板块 → 可用动作」（工具装配的事实源）。

    为什么必须筛：把无权限的板块/动作也暴露给模型，模型会据此误判自身能力
    （实测：零授权时仍宣称"我可用 builtin_tool 与 schedule_task 两个板块"），
    并反复触发注定被拒的调用——既浪费轮次，又在审计表里堆满 denied 噪音，
    而管理员无从分辨"真的试过"与"根本无权试"。

    过滤是**纵深防御**，不是唯一闸门：执行层仍按同一 ``permission_code``
    再校验一次（``BoardToolExecutor.assert_allowed``），此处漏筛只会浪费一次
    调用，不会越权。
    """
    granted = {str(code) for code in (effective_permissions or [])}
    allowed: dict[str, list[str]] = {}
    for declared in BOARD_ACTIONS:
        if declared.permission_code in granted:
            allowed.setdefault(declared.board, []).append(declared.action)
    return {board: sorted(actions) for board, actions in allowed.items()}
