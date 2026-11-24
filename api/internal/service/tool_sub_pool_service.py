"""工具子池归属查询与执行位置过滤（唯一权威入口）。

背景（I-010）：工具侧此前没有池归属，云端会话照样装配本机类工具
（os_terminal / os_file_task / computer_action 等），模型误选后返回
「这一步需要在你的电脑上执行」，整轮停摆。这里把「哪些工具需要用户设备执行」
收敛到 `sub_pool_definition(pool_type='tool', name='local_device')` +
`tool_sub_pool_member` 两张表，由 `filter_tools_for_execution_target` 在
运行时装配完成后统一剔除。

设计约束：
- **单一入口**：App 运行时装配（`AppRuntimeService.build_runtime_tools_for_config`）
  与助手装配（`AssistantAgentService._mount_runtime_tools`，含按需挂载/子任务挂载）
  都调用本模块的过滤函数，禁止各自再写一套 name 判断。
- **故障不阻断装配**：池查询失败时返回空集合/False（记 warning），过滤函数
  视为「没有需要排除的工具」，保持原有装配结果。
- **只过滤装配结果**，不改工具实现；设备执行（或未注入执行目标的历史后台链路）
  保持全量工具。
"""

import logging
from typing import Any

from internal.entity.execution_target_entity import ExecutionTarget
from internal.extension.database_extension import db
from internal.model.sub_pool_definition import SubPoolDefinition
from internal.model.tool_sub_pool_member import ToolSubPoolMember

logger = logging.getLogger(__name__)

# 工具子池的 pool_type 与「本机执行」池名（与迁移种子一致）
TOOL_POOL_TYPE = "tool"
LOCAL_DEVICE_POOL_NAME = "local_device"
DEFAULT_TOOL_KIND = "builtin"


class ToolSubPoolService:
    """读取工具↔子池成员关系；所有查询失败均降级为空结果，不抛异常。"""

    def __init__(self, session=None):
        self._session = session
        # 同一实例内按 tool_kind 记忆 local_device 成员：装配一轮只查一次库。
        self._local_device_names: dict[str, set[str]] = {}

    @property
    def session(self):
        """惰性取库会话：未配置/未初始化时抛出，由各查询方法的 try/except 降级。"""
        if self._session is None:
            self._session = db.session
        return self._session

    def list_tool_names_in_pool(
        self,
        pool_type: str,
        pool_name: str,
        tool_kind: str = DEFAULT_TOOL_KIND,
    ) -> set[str]:
        """返回指定池内某类工具的名字集合；查询失败返回空集合。"""
        try:
            rows = (
                self.session.query(ToolSubPoolMember.tool_name)
                .join(
                    SubPoolDefinition,
                    ToolSubPoolMember.sub_pool_id == SubPoolDefinition.id,
                )
                .filter(
                    SubPoolDefinition.pool_type == pool_type,
                    SubPoolDefinition.name == pool_name,
                    ToolSubPoolMember.tool_kind == tool_kind,
                )
                .all()
            )
            return {str(row[0]) for row in rows if row and row[0]}
        except Exception:
            logger.warning(
                "查询工具子池成员失败 pool_type=%s pool_name=%s tool_kind=%s，按空池降级",
                pool_type,
                pool_name,
                tool_kind,
                exc_info=True,
            )
            return set()

    def list_pool_names_for_tool(
        self,
        tool_kind: str,
        tool_name: str,
    ) -> list[str]:
        """反向查询：某工具属于哪些工具池（排查/管理用）；查询失败返回空列表。"""
        normalized = str(tool_name or "").strip()
        if not normalized:
            return []
        try:
            rows = (
                self.session.query(SubPoolDefinition.name)
                .join(
                    ToolSubPoolMember,
                    ToolSubPoolMember.sub_pool_id == SubPoolDefinition.id,
                )
                .filter(
                    SubPoolDefinition.pool_type == TOOL_POOL_TYPE,
                    ToolSubPoolMember.tool_kind == tool_kind,
                    ToolSubPoolMember.tool_name == normalized,
                )
                .order_by(SubPoolDefinition.sort_order)
                .all()
            )
            return [str(row[0]) for row in rows if row and row[0]]
        except Exception:
            logger.warning(
                "查询工具所属子池失败 tool_kind=%s tool_name=%s，按无归属降级",
                tool_kind,
                normalized,
                exc_info=True,
            )
            return []

    def is_tool_local_device(
        self,
        tool_kind: str,
        tool_name: str,
    ) -> bool:
        """工具是否属于「本地工具集」（需要用户设备执行）；查询失败返回 False。"""
        normalized = str(tool_name or "").strip()
        if not normalized:
            return False
        kind = str(tool_kind or DEFAULT_TOOL_KIND)
        if kind not in self._local_device_names:
            self._local_device_names[kind] = self.list_tool_names_in_pool(
                TOOL_POOL_TYPE, LOCAL_DEVICE_POOL_NAME, kind
            )
        return normalized in self._local_device_names[kind]


def filter_tools_for_execution_target(
    tools: list[Any],
    execution_target: ExecutionTarget | None,
    *,
    service: ToolSubPoolService | None = None,
) -> list[Any]:
    """按执行目标过滤运行时工具（唯一过滤入口）。

    - 云端（含未绑定设备）：逐个剔除 `local_device` 子池内的工具；
    - 设备执行 / 未注入目标（legacy 后台链路）：原样返回；
    - 池查询异常：成员集合为空 → 不过滤，避免池故障阻断工具装配。
    """
    tool_list = list(tools or [])
    if execution_target is None or not execution_target.is_cloud:
        return tool_list

    pool_service = service or ToolSubPoolService()
    filtered: list[Any] = []
    excluded_names: list[str] = []
    for tool in tool_list:
        tool_name = str(getattr(tool, "name", "") or "")
        if pool_service.is_tool_local_device(DEFAULT_TOOL_KIND, tool_name):
            excluded_names.append(tool_name)
        else:
            filtered.append(tool)
    if excluded_names:
        logger.info(
            "云端执行目标：已剔除本机工具 %d 个（local_device 子池）", len(excluded_names)
        )
        # 排查「云端为什么没有 os_* 工具」时，需要看到工具与池的对应关系；
        # 仅 DEBUG 打开时反查，正常请求不额外查库。
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "剔除明细（工具 -> 所属工具池）: %s",
                {
                    name: pool_service.list_pool_names_for_tool(DEFAULT_TOOL_KIND, name)
                    for name in excluded_names
                },
            )
    return filtered
