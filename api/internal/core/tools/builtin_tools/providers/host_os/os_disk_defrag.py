"""本机磁盘碎片整理/优化工具（写操作，高风险）：分析并整理机械盘、优化固态盘。

走 Windows 官方 defrag.exe：analyze（/A）只读分析碎片率与介质类型（免确认）；
optimize（/O 自动，或 /D 整理 /X 合并 /K slab /L 重修剪）需要管理员权限与用户确认。
仅允许固定本地盘。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsDiskDefragInput(BaseModel):
    """本机磁盘碎片整理输入。"""

    op: Literal["list_volumes", "analyze", "optimize", "status"] = Field(
        ...,
        description=(
            "list_volumes=列出可整理的固定本地盘与剩余空间；"
            "analyze=只读分析（碎片率、介质类型 SSD/HDD、容量，需要管理员权限）；"
            "optimize=执行优化/整理（需管理员权限与用户确认）；status=查看历史整理记录"
        ),
    )
    drive: str = Field("", description="目标盘，如 C:（默认系统盘）")
    mode: Literal["auto", "defrag", "consolidate", "slab", "retrim"] = Field(
        "auto",
        description=(
            "op=optimize 的方式：auto=按介质自动（SSD 走重修剪、HDD 走整理，推荐）；"
            "defrag=传统碎片整理（HDD）；consolidate=合并可用空间；slab=slab 合并；retrim=SSD 重修剪"
        ),
    )
    confirm: bool = Field(False, description="op=optimize 必须为 true（且需先 analyze 并把结果给用户确认）")
    task_id: str = Field("", description="关联任务 ID，用于审计")
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _build_disk_card(op: str, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """把 worker 结果整理成前端卡片载荷（磁盘状态 + 可选动作）。

    - `list_volumes`：可整理的固定本地盘（容量/文件系统/是否系统盘）+ 是否管理员；
    - `analyze`：目标盘碎片率、介质类型（SSD/HDD）、建议、卷容量；
    - `optimize`：执行结果（模式/耗时/碎片率）+ 历史记录；
    - `status`：历史整理记录。
    """
    if not isinstance(result, dict) or not result.get("ok"):
        return None
    card: dict[str, Any] = {
        "kind": "defrag",
        "op": op,
        "is_admin": bool(result.get("is_admin")),
        "needs_admin": bool(result.get("needs_admin")),
    }
    if op == "list_volumes":
        card["volumes"] = [
            {
                "drive": str(row.get("drive") or ""),
                "filesystem": str(row.get("filesystem") or ""),
                "free_bytes": int(row.get("free_bytes") or 0),
                "total_bytes": int(row.get("total_bytes") or 0),
                "is_system_drive": bool(row.get("is_system_drive")),
            }
            for row in (result.get("volumes") or [])
            if isinstance(row, dict)
        ]
        return card
    if op == "status":
        card["runs"] = [
            {
                "drive": str(row.get("drive") or ""),
                "mode": str(row.get("mode") or ""),
                "started_at": int(row.get("started_at") or 0),
                "duration_seconds": int(row.get("duration_seconds") or 0),
                "ok": bool(row.get("ok")),
                "fragmentation_percent": row.get("fragmentation_percent"),
            }
            for row in (result.get("runs") or [])
            if isinstance(row, dict)
        ]
        return card

    volume = result.get("volume") if isinstance(result.get("volume"), dict) else {}
    card["drive"] = str(volume.get("drive") or payload.get("drive") or "")
    card["fragmentation_percent"] = result.get("fragmentation_percent")
    card["media_type"] = str(result.get("media_type") or "")
    card["recommendation"] = str(result.get("recommendation") or result.get("message") or "")
    card["volume"] = {
        "total_bytes": int(volume.get("total_bytes") or 0),
        "free_bytes": int(volume.get("free_bytes") or 0),
        "filesystem": str(volume.get("filesystem") or ""),
    }
    if op == "optimize":
        card["mode"] = str(payload.get("mode") or "auto")
        entry = result.get("entry") if isinstance(result.get("entry"), dict) else {}
        card["duration_seconds"] = int(entry.get("duration_seconds") or 0)
        card["runs"] = [{
            "drive": str(entry.get("drive") or card["drive"]),
            "mode": str(entry.get("mode") or card["mode"]),
            "started_at": int(entry.get("started_at") or 0),
            "duration_seconds": int(entry.get("duration_seconds") or 0),
            "ok": bool(entry.get("ok")),
            "fragmentation_percent": entry.get("fragmentation_percent"),
        }] if entry else []
    return card


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/defrag",
        error_prefix="执行本机磁盘整理失败",
    )


def _device_defrag_timeout() -> int:
    """整理时长上限：读 admin runtime_limits（worker 侧 env 会再夹一次硬上限）。

    大容量机械盘整盘整理可能数小时；管理员在 `/admin/global-control-config`
    的 runtime_limits 里调 device_defrag_max_timeout_seconds，改完立即生效。
    """
    try:
        from ..host_background_job import resolve_device_timeouts

        return int(resolve_device_timeouts()["device_defrag_max_timeout_seconds"])
    except Exception:  # noqa: BLE001 - 读配置失败时回退 worker 默认
        return 4 * 3600


class OsDiskDefragTool(BaseTool):
    """本机磁盘碎片整理工具（分析只读、整理高风险）。"""

    name: str = "os_disk_defrag"
    description: str = (
        "分析并整理本机磁盘碎片（走 Windows 官方 defrag）："
        "op=analyze 只读给出碎片率、介质类型（SSD/HDD）与建议；"
        "用户同意后 op=optimize（confirm=true）执行——固态盘做重修剪（TRIM），机械盘做碎片整理。"
        "需要管理员权限；仅支持固定本地盘。"
        "用户说「电脑变慢 / 磁盘碎片整理 / 优化硬盘 / 机械盘卡顿」时使用本工具。"
    )
    args_schema: type[BaseModel] = OsDiskDefragInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        op = _normalize_text(kwargs.get("op") or "").lower()
        if op not in {"list_volumes", "analyze", "optimize", "status"}:
            return json.dumps(
                {"ok": False, "error": "op 必须为 list_volumes/analyze/optimize/status"},
                ensure_ascii=False,
            )
        payload: dict[str, Any] = {
            "op": op,
            "drive": _normalize_text(kwargs.get("drive")),
            "mode": _normalize_text(kwargs.get("mode")) or "auto",
            "confirm": bool(kwargs.get("confirm")),
            "task_id": _normalize_text(kwargs.get("task_id")),
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id or kwargs.get("session_id")),
        }
        # 整理时长上限：admin runtime_limits 为权威（worker 侧 env 只作硬上限保护）
        if op in {"analyze", "optimize"}:
            payload["timeout_seconds"] = _device_defrag_timeout()
        result = _call_worker(payload)
        card = _build_disk_card(op, payload, result)
        if card is not None:
            result = {**result, "disk_card": card}
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_disk_defrag(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机磁盘碎片整理工具。"""
    return OsDiskDefragTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
