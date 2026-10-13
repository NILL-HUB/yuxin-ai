"""本机系统信息工具（只读）：进程列表 / 显示器布局与 DPI / 注册表读取。

全部为只读操作，不改变系统状态；Windows 专属 op（显示器/注册表）在非 Windows
主机由 worker 返回结构化错误。配套的系统写操作见 os_system_control（需确认）。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsSystemInspectInput(BaseModel):
    """本机系统信息查询输入（只读）。"""

    op: Literal["process_list", "display_info", "registry_get", "registry_list"] = Field(
        ...,
        description=(
            "process_list=进程列表（按内存/CPU/名称排序）；display_info=显示器布局与 DPI 缩放；"
            "registry_get=读取注册表单个值；registry_list=列出注册表键的子键与值"
        ),
    )
    sort_by: str = Field("memory", description="op=process_list 排序：memory/cpu/name")
    limit: int = Field(20, ge=1, le=50, description="op=process_list 返回条数上限")
    name_filter: str = Field("", description="op=process_list 按进程名子串过滤（不区分大小写）")
    hive: str = Field("HKCU", description="op=registry_* 注册表根：HKCU 或 HKLM")
    path: str = Field(
        "",
        description="op=registry_* 注册表键路径（如 Software\\Microsoft\\Windows\\CurrentVersion\\Run）",
    )
    name: str = Field("", description="op=registry_get 值名（空字符串=默认值）")
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/system",
        error_prefix="查询本机系统信息失败",
    )


class OsSystemInspectTool(BaseTool):
    """本机系统信息查询工具（只读）。"""

    name: str = "os_system_inspect"
    description: str = (
        "查询本机系统信息（只读）：进程列表（谁占内存/CPU、可疑进程排查）、"
        "显示器布局与 DPI 缩放（多屏坐标、排查截图模糊/点击偏移）、"
        "注册表读取（查软件配置与开机自启动项）。用户说「电脑卡了」「谁在吃内存」"
        "「我的屏幕缩放是多少」时先用本工具；需要终止进程/修改注册表时改用 os_system_control。"
    )
    args_schema: type[BaseModel] = OsSystemInspectInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        payload = {
            "op": _normalize_text(kwargs.get("op") or "").lower(),
            "sort_by": _normalize_text(kwargs.get("sort_by")) or "memory",
            "limit": int(kwargs.get("limit") or 20),
            "name_filter": _normalize_text(kwargs.get("name_filter")),
            "hive": _normalize_text(kwargs.get("hive")) or "HKCU",
            "path": _normalize_text(kwargs.get("path")),
            "name": _normalize_text(kwargs.get("name")),
            "requester": _normalize_text(kwargs.get("requester") or self.requester),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(kwargs.get("session_id") or self.session_id),
        }
        return json.dumps(_call_worker(payload), ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_system_inspect(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机系统信息查询工具。"""
    return OsSystemInspectTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
