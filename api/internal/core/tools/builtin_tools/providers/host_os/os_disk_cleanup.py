"""本机磁盘清理工具（写操作，高风险）：扫描 / 清理 C 盘垃圾（临时文件、缓存、日志）。

安全模型：清理范围被 worker 侧白名单根目录锁死（临时 / 缓存 / 日志目录），
叠加时间阈值（默认只动 24 小时前未修改的文件）、用户产物扩展名保护名单与
链接目录跳过；pagefile / WinSxS / DriverStore / Windows.old / .NET 映像等
高风险项只报告体积、不提供删除。工具调用先 scan 展示清单，经用户确认后再 clean。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsDiskCleanupInput(BaseModel):
    """本机磁盘清理输入。"""

    op: Literal["list", "scan", "clean"] = Field(
        ...,
        description=(
            "list=列出可用清理分类；scan=只读扫描，返回各分类文件数与可释放体积（不改动任何文件）；"
            "clean=执行清理（永久删除，需用户确认后传 confirm=true）"
        ),
    )
    categories: list[str] = Field(
        default_factory=list,
        description=(
            "要处理的分类 ID 列表；留空时 scan 扫描全部默认分类、clean 清理全部默认分类。"
            "常见：user_temp（用户临时文件）、browser_cache（浏览器缓存）、app_cache（软件缓存与日志）、"
            "d3d_cache、crash_dumps、system_logs、windows_update_cache、thumbnail_cache、"
            "recent_items（最近使用痕迹）、recycle_bin（系统回收站）"
        ),
    )
    min_age_hours: int = Field(
        0,
        ge=0,
        le=8760,
        description="只清理超过该小时数未修改的文件；0=使用分类默认值（临时文件 24h、日志 168h）",
    )
    max_files: int = Field(
        200000,
        ge=1,
        le=1000000,
        description="op=clean 单次最多删除的文件数上限",
    )
    confirm: bool = Field(
        False,
        description="op=clean 必须为 true，且必须是在向用户展示 scan 结果并获得同意之后",
    )
    task_id: str = Field("", description="关联任务 ID，用于审计")
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/cleanup",
        error_prefix="执行本机磁盘清理失败",
    )


class OsDiskCleanupTool(BaseTool):
    """本机 C 盘清理工具（扫描只读、清理高风险）。"""

    name: str = "os_disk_cleanup"
    description: str = (
        "清理本机 C 盘垃圾：先 op=scan 扫描（只读）得到各分类的文件数与可释放体积，"
        "把清单给用户看并征得同意后，再 op=clean（confirm=true）执行。"
        "可清理：临时文件、浏览器缓存、软件缓存与日志、着色器缓存、崩溃转储、系统日志、"
        "缩略图缓存、更新缓存、最近使用痕迹、系统回收站。"
        "pagefile/休眠文件、WinSxS、DriverStore、Windows.old、.NET 映像只报告不删除。"
        "用户说「C 盘满了 / 空间不够 / 电脑垃圾多 / 帮我清理一下」时使用本工具。"
    )
    args_schema: type[BaseModel] = OsDiskCleanupInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        op = _normalize_text(kwargs.get("op") or "").lower()
        if op not in {"list", "scan", "clean"}:
            return json.dumps(
                {"ok": False, "error": "op 必须为 list/scan/clean"},
                ensure_ascii=False,
            )
        payload: dict[str, Any] = {
            "op": op,
            "categories": [str(c).strip() for c in (kwargs.get("categories") or []) if str(c).strip()],
            "min_age_hours": int(kwargs.get("min_age_hours") or 0),
            "max_files": int(kwargs.get("max_files") or 200000),
            "confirm": bool(kwargs.get("confirm")),
            "task_id": _normalize_text(kwargs.get("task_id")),
            "requester": _normalize_text(kwargs.get("requester") or self.requester),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(kwargs.get("session_id") or self.session_id),
        }
        return json.dumps(_call_worker(payload), ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_disk_cleanup(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机磁盘清理工具。"""
    return OsDiskCleanupTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
