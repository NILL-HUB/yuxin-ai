import time
from copy import deepcopy


BUILTIN_TOOL_SUB_POOLS = [
    {
        "name": "general",
        "label": "通用工具",
        "description": "适合通用任务的工具池",
        "visible_to_user": True,
    },
    {
        "name": "mcp",
        "label": "MCP 工具",
        "description": "通过 MCP Provider 暴露的工具池",
        "visible_to_user": True,
    },
    {
        "name": "api",
        "label": "API 工具",
        "description": "通过 OpenAPI Schema 接入的工具池",
        "visible_to_user": True,
    },
    {
        "name": "builtin",
        "label": "内置工具",
        "description": "系统内置工具池",
        "visible_to_user": True,
    },
    {
        "name": "knowledge",
        "label": "知识库工具",
        "description": "系统知识、用户资料和知识检索工具池",
        "visible_to_user": True,
    },
    {
        "name": "memory",
        "label": "长期记忆",
        "description": "用户长期记忆读取与确认工具池",
        "visible_to_user": True,
    },
    {
        "name": "external_data",
        "label": "外部数据源",
        "description": "外部数据源连接和同步工具池",
        "visible_to_user": True,
    },
    {
        "name": "system_admin",
        "label": "系统管理",
        "description": "仅管理员可见的高权限工具池",
        "visible_to_user": False,
    },
]

_POOL_TYPE = "tool"
_cache: dict = {}
_CACHE_TTL = 60


def _load_pools_from_db():
    try:
        from internal.extension.database_extension import db
        from internal.model.sub_pool_definition import SubPoolDefinition

        rows = (
            db.session.query(SubPoolDefinition)
            .filter(
                SubPoolDefinition.pool_type == _POOL_TYPE,
                SubPoolDefinition.enabled.is_(True),
            )
            .order_by(SubPoolDefinition.sort_order)
            .all()
        )
        if not rows:
            return None
        return [
            {
                "name": r.name,
                "label": r.label,
                "description": r.description or "",
                "visible_to_user": r.visible_to_user,
            }
            for r in rows
        ]
    except Exception:
        return None


def _get_pools():
    now = time.time()
    cached = _cache.get(_POOL_TYPE)
    if cached and (now - cached["ts"]) < _CACHE_TTL:
        return cached["pools"]
    db_pools = _load_pools_from_db()
    pools = db_pools if db_pools is not None else BUILTIN_TOOL_SUB_POOLS
    _cache[_POOL_TYPE] = {"pools": pools, "ts": now}
    return pools


def refresh_cache():
    _cache.pop(_POOL_TYPE, None)


class ToolSubPoolRegistry:
    def __init__(self, pools=None):
        self._override = pools

    @property
    def _pools(self):
        return self._override if self._override is not None else _get_pools()

    @property
    def _pool_map(self):
        return {pool["name"]: deepcopy(pool) for pool in self._pools}

    def list_pools(self) -> list[dict]:
        return [deepcopy(pool) for pool in self._pools]

    def get_pool(self, name: str | None) -> dict:
        return deepcopy(self._pool_map.get(name or "", self._pool_map.get("general") or self._pools[0]))

    def normalize_pool_name(self, name: str | None) -> str:
        return self.get_pool(name)["name"]


# ---------------------------------------------------------------------------
# 执行位置子池（local_device）—— 需要用户设备执行的工具
#
# 单一权威：迁移 `7d3f9a1c5e2b_tool_sub_pool_member.py`（首次播种）与
# `ToolSubPoolService.ensure_local_device_pool()`（启动幂等自愈）都从这里取，
# 新增本机工具时只改这一处（漏改会导致云端静默不剔除，见 2026-11-24 I-010）。
# ---------------------------------------------------------------------------
LOCAL_DEVICE_POOL = {
    "name": "local_device",
    "label": "本地工具集",
    "description": "需要用户设备执行的工具（系统操作/文件/剪辑等）；云端会话不装配此子池的工具。",
    "visible_to_user": False,
    "is_system": True,
}

# 与 providers/host_os（14 个）+ computer_control（1 个）+ video_deconstruct 对齐；
# 云端沙箱可用的 execute_code / browser_action 不在此列。
#
# ⚠️ 新增 host_os 工具必须同步本清单（漏登记 = 云端会话静默不剔除该工具，
# 模型能申请到本机工具却执行不了）。2026-12-09 实测：`os_elevated`（12-03 新增）
# 漏登记，云端会话申请「读 C 盘」时拿到提权工具并弹「按需提权」审批。
# 守卫：`test/internal/service/test_local_device_pool_membership.py` 遍历目录自动比对。
LOCAL_DEVICE_TOOL_NAMES: tuple[str, ...] = (
    "os_system_inspect",
    "os_disk_cleanup",
    "os_disk_defrag",
    "os_clipboard",
    "os_terminal",
    "os_recycle_bin",
    "os_snapshot",
    "os_workspace_scope",
    "os_app_mover",
    "os_file_task",
    "os_notify",
    "os_elevated",
    "video_deconstruct",
    "os_system_control",
    "computer_action",
)
