"""本机软件搬家工具（写操作，高风险）：把装在 C 盘的程序搬到其他盘。

原理：robocopy 复制到目标盘 → 删除原目录 → 原路径建 junction，
程序绝对路径不变（注册表/服务/快捷方式无需改写）；可回滚。
系统区域（Windows/WindowsApps/Package Cache）、系统组件与运行库、被服务引用的程序、
正在运行的程序一律拒绝；扫描只读免确认，搬家与回滚逐次确认。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsAppMoverInput(BaseModel):
    """本机软件搬家输入。"""

    op: Literal["list_drives", "scan", "move", "rollback", "list_moves"] = Field(
        ...,
        description=(
            "list_drives=列出可选的固定本地盘与剩余空间；"
            "scan=只读扫描源盘上可搬家的程序（含体积、是否已是链接、是否在运行）；"
            "move=执行搬家（需用户确认后传 confirm=true）；"
            "rollback=按 move_id 撤销一次搬家；list_moves=查看历史搬家记录与当前链接状态"
        ),
    )
    source_drive: str = Field("", description="op=scan 的源盘，如 C:（默认系统盘）")
    install_dir: str = Field("", description="op=move 要搬家的程序安装目录（来自 scan 结果）")
    target_root: str = Field(
        "",
        description="op=move 的目标目录，如 D:\\软件搬家目录（程序会搬到 <target_root>\\<程序目录名>）",
    )
    name: str = Field("", description="程序显示名（写入搬家记录，便于回滚识别）")
    size_bytes: int = Field(0, ge=0, description="程序目录体积（来自 scan；用于目标盘空间校验）")
    move_id: str = Field("", description="op=rollback 的搬家记录 ID")
    confirm: bool = Field(False, description="op=move/rollback 必须为 true（且需先向用户展示 scan 结果并获得同意）")
    task_id: str = Field("", description="关联任务 ID，用于审计")
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _build_disk_card(op: str, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """把 worker 结果整理成前端卡片载荷（磁盘现状 + 可选动作）。

    - `scan`：候选程序（体积/链接状态/是否在运行）+ 被拒原因 + 目标盘空间；
    - `list_drives`：各固定盘剩余空间（供选择目标盘）；
    - `list_moves`：历史搬家记录（含链接当前状态，供「搬回」）；
    - `move`/`rollback`：执行结果。
    """
    if not isinstance(result, dict) or not result.get("ok"):
        return None
    card: dict[str, Any] = {"kind": "mover", "op": op}

    if op == "list_drives":
        card["drives"] = [
            {
                "drive": str(row.get("drive") or ""),
                "free_bytes": int(row.get("free_bytes") or 0),
                "total_bytes": int(row.get("total_bytes") or 0),
                "is_system_drive": bool(row.get("is_system_drive")),
            }
            for row in (result.get("drives") or [])
            if isinstance(row, dict)
        ]
        return card

    if op == "scan":
        # 目标盘空间随扫描结果一起给前端（卡片里直接选目标盘，不必再点一次）
        card["drives"] = [
            {
                "drive": str(row.get("drive") or ""),
                "free_bytes": int(row.get("free_bytes") or 0),
                "total_bytes": int(row.get("total_bytes") or 0),
                "is_system_drive": bool(row.get("is_system_drive")),
            }
            for row in (result.get("drives") or [])
            if isinstance(row, dict)
        ]
        items: list[dict[str, Any]] = []
        for row in result.get("candidates") or []:
            if not isinstance(row, dict):
                continue
            link_state = str(row.get("link_state") or "none")
            running = len(row.get("running_processes") or [])
            movable = link_state == "none" and running == 0
            items.append({
                "name": str(row.get("name") or ""),
                "install_dir": str(row.get("install_dir") or ""),
                "size_bytes": int(row.get("size_bytes") or 0),
                "link_state": link_state,
                "running": running,
                "movable": movable,
                "reason": (
                    "已是链接，无需重复搬家" if link_state == "junction_ok"
                    else ("程序正在运行，先关闭再搬家" if running else "")
                ),
            })
        card["items"] = items
        card["rejected"] = [
            {"name": str(row.get("name") or ""), "reason": str(row.get("reason") or "")}
            for row in (result.get("rejected") or [])[:20]
            if isinstance(row, dict)
        ]
        card["source_drive"] = str(result.get("source_drive") or "")
        return card

    if op == "list_moves":
        card["moves"] = [
            {
                "id": str(row.get("id") or ""),
                "name": str(row.get("name") or ""),
                "src": str(row.get("src") or ""),
                "dst": str(row.get("dst") or ""),
                "size_bytes": int(row.get("size_bytes") or 0),
                "status": str(row.get("status") or ""),
                "link_state": str(row.get("current_link_state") or ""),
            }
            for row in (result.get("entries") or [])
            if isinstance(row, dict)
        ]
        return card

    # move / rollback：执行结果（成功带 entry，失败带 errors）
    entry = result.get("entry") if isinstance(result.get("entry"), dict) else None
    card["result"] = {
        "dry_run": bool(result.get("dry_run")),
        "name": str((entry or {}).get("name") or payload.get("name") or ""),
        "src": str((entry or {}).get("src") or payload.get("install_dir") or ""),
        "dst": str((entry or {}).get("dst") or ""),
        "move_id": str((entry or {}).get("id") or ""),
        "size_bytes": int((entry or {}).get("size_bytes") or payload.get("size_bytes") or 0),
        "errors": [str(item) for item in (result.get("errors") or [])],
    }
    return card


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/mover",
        error_prefix="执行本机软件搬家失败",
    )


def _device_mover_timeout() -> int:
    """搬移时长上限：读 admin runtime_limits（worker 侧 env 会再夹一次硬上限）。

    百万级小文件 + 慢盘可能超过默认 2 小时；管理员在
    `/admin/global-control-config` 的 runtime_limits 里调
    device_mover_timeout_seconds，改完立即生效。
    """
    try:
        from ..host_background_job import resolve_device_timeouts

        return int(resolve_device_timeouts()["device_mover_timeout_seconds"])
    except Exception:  # noqa: BLE001 - 读配置失败时回退 worker 默认
        return 2 * 3600


class OsAppMoverTool(BaseTool):
    """本机软件搬家工具（扫描只读、搬家高风险）。"""

    name: str = "os_app_mover"
    description: str = (
        "把装在 C 盘的程序搬到其他盘以释放系统盘空间（软件搬家）。"
        "流程：op=list_drives 看目标盘空间 → op=scan 得到可搬家程序清单（体积/是否在运行）→ "
        "用户同意后 op=move（confirm=true）执行；原路径会自动创建 junction，程序照常使用；"
        "不满意可 op=rollback 搬回。系统区域、系统组件/运行库、被服务引用或正在运行的程序会被拒绝。"
        "用户说「C 盘满了想把软件搬到D盘 / 软件搬家 / 把游戏挪到别的盘」时使用本工具。"
    )
    args_schema: type[BaseModel] = OsAppMoverInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        op = _normalize_text(kwargs.get("op") or "").lower()
        if op not in {"list_drives", "scan", "move", "rollback", "list_moves"}:
            return json.dumps(
                {"ok": False, "error": "op 必须为 list_drives/scan/move/rollback/list_moves"},
                ensure_ascii=False,
            )
        payload: dict[str, Any] = {
            "op": op,
            "source_drive": _normalize_text(kwargs.get("source_drive")),
            "install_dir": _normalize_text(kwargs.get("install_dir")),
            "target_root": _normalize_text(kwargs.get("target_root")),
            "name": _normalize_text(kwargs.get("name")),
            "size_bytes": int(kwargs.get("size_bytes") or 0),
            "move_id": _normalize_text(kwargs.get("move_id")),
            "confirm": bool(kwargs.get("confirm")),
            "task_id": _normalize_text(kwargs.get("task_id")),
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id or kwargs.get("session_id")),
        }
        # 搬移时长上限：admin runtime_limits 为权威（worker 侧 env 只作硬上限保护）
        if op in {"move", "rollback"}:
            payload["timeout_seconds"] = _device_mover_timeout()
        result = _call_worker(payload)
        card = _build_disk_card(op, payload, result)
        if card is not None:
            result = {**result, "disk_card": card}
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_app_mover(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机软件搬家工具。"""
    return OsAppMoverTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
