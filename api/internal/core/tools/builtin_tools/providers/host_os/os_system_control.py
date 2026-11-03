"""本机系统操作工具（写操作，高风险）：终止进程 / 注册表写入与删除。

所有 op 均为不可恢复的系统写操作：平台侧经确认卡逐次把关（ToolPolicy
always_confirm，卡片展示具体动作与参数），worker 侧对关键系统进程与注册表
敏感区域 fail-closed 拒绝。只读查询见 os_system_inspect。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsSystemControlInput(BaseModel):
    """本机系统写操作输入（高风险，需用户确认）。"""

    op: Literal["process_kill", "registry_set", "registry_delete"] = Field(
        ...,
        description=(
            "process_kill=终止进程；registry_set=写入/更新注册表值；"
            "registry_delete=删除注册表值或空键（不递归）"
        ),
    )
    pid: int | None = Field(None, description="op=process_kill 目标进程 PID（与 process_name 二选一）")
    process_name: str = Field("", description="op=process_kill 进程名（如 chrome.exe；与 pid 二选一，会终止所有同名进程）")
    force: bool = Field(False, description="op=process_kill true=强制结束（kill），false=请求退出（terminate）")
    hive: str = Field("HKCU", description="op=registry_* 注册表根：HKCU 或 HKLM（HKLM 仅允许 Software 子树）")
    path: str = Field("", description="op=registry_* 注册表键路径（如 Software\\Demo）")
    value_name: str = Field("", description="op=registry_set 值名；op=registry_delete 留空=删除该空键")
    value: str | int = Field("", description="op=registry_set 要写入的值（REG_DWORD/REG_QWORD 传整数）")
    value_type: str = Field(
        "REG_SZ",
        description="op=registry_set 值类型：REG_SZ/REG_EXPAND_SZ/REG_DWORD/REG_QWORD",
    )
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/system",
        error_prefix="执行本机系统操作失败",
    )


class OsSystemControlTool(BaseTool):
    """本机系统写操作工具（高风险，需确认）。"""

    name: str = "os_system_control"
    description: str = (
        "执行本机系统写操作（高风险，每次调用需用户确认）："
        "process_kill 终止进程（如「把卡住的 Chrome 关掉」）；"
        "registry_set/registry_delete 写入或删除注册表值（如「关掉某个软件的开机自启动」）。"
        "关键系统进程与注册表敏感区域会被安全守卫拒绝；"
        "只想查看进程/注册表时用 os_system_inspect（只读、免确认）。"
    )
    args_schema: type[BaseModel] = OsSystemControlInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        op = _normalize_text(kwargs.get("op") or "").lower()
        payload: dict[str, Any] = {"op": op}
        if op == "process_kill":
            payload.update({
                "pid": kwargs.get("pid"),
                "name": _normalize_text(kwargs.get("process_name")),
                "force": bool(kwargs.get("force")),
            })
        elif op in {"registry_set", "registry_delete"}:
            payload.update({
                "hive": _normalize_text(kwargs.get("hive")) or "HKCU",
                "path": _normalize_text(kwargs.get("path")),
                "name": _normalize_text(kwargs.get("value_name")),
            })
            if op == "registry_set":
                payload.update({
                    "value": kwargs.get("value"),
                    "type": _normalize_text(kwargs.get("value_type")) or "REG_SZ",
                })
        else:
            return json.dumps(
                {"ok": False, "error": "op 必须为 process_kill/registry_set/registry_delete"},
                ensure_ascii=False,
            )
        payload.update({
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id or kwargs.get("session_id")),
        })
        return json.dumps(_call_worker(payload), ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_system_control(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机系统操作工具。"""
    return OsSystemControlTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
