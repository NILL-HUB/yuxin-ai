"""本机系统通知工具：发送 Windows 桌面通知（toast）。

用于长任务完成提醒（「跑完弹个通知告诉我」）——独立成工具而不是并入
os_system_control，避免无害的通知被高风险工具的确认卡连坐。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsNotifyInput(BaseModel):
    """本机系统通知输入。"""

    title: str = Field("", description="通知标题（默认「钰见我」，上限 64 字符）")
    message: str = Field(..., description="通知正文（上限 256 字符）")
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/system",
        error_prefix="发送本机通知失败",
    )


class OsNotifyTool(BaseTool):
    """本机系统通知工具。"""

    name: str = "os_notify"
    description: str = (
        "在用户电脑上弹出系统通知（标题 + 正文）。用于长任务完成后提醒用户"
        "（「跑完/导出完弹个通知」），用户离开电脑后回来能看到。"
    )
    args_schema: type[BaseModel] = OsNotifyInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        payload = {
            "op": "notify",
            "title": _normalize_text(kwargs.get("title")),
            "message": _normalize_text(kwargs.get("message")),
            "requester": _normalize_text(kwargs.get("requester") or self.requester),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(kwargs.get("session_id") or self.session_id),
        }
        return json.dumps(_call_worker(payload), ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_notify(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机系统通知工具。"""
    return OsNotifyTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
