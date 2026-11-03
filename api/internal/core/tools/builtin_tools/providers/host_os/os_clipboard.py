"""本机剪贴板工具：读取/写入系统剪贴板文本。

- mode=get 读取当前剪贴板内容（内容会进入对话上下文，属于产品行为、用户可见）；
- mode=set 把文本写入剪贴板（上限 10000 字符），便于「帮我写好内容，我自己去粘贴」。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker


logger = logging.getLogger(__name__)


class OsClipboardInput(BaseModel):
    """本机剪贴板操作输入。"""

    mode: Literal["get", "set"] = Field(
        ...,
        description="get=读取当前剪贴板文本；set=把 text 写入剪贴板",
    )
    text: str = Field("", description="mode=set 时要写入剪贴板的文本（上限 10000 字符）")
    requester: str = Field("", description="调用方账号 ID，用于审计")


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/system",
        error_prefix="操作本机剪贴板失败",
    )


class OsClipboardTool(BaseTool):
    """本机剪贴板读写工具。"""

    name: str = "os_clipboard"
    description: str = (
        "读写本机系统剪贴板：mode=get 读取用户刚复制的内容（直接整理，不用用户再粘贴一遍）；"
        "mode=set 把整理好的文本放进剪贴板（用户随后自行粘贴）。"
        "用户在别处复制了内容让你处理、或让你准备内容供粘贴时使用。"
    )
    args_schema: type[BaseModel] = OsClipboardInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        mode = _normalize_text(kwargs.get("mode") or "").lower()
        if mode == "get":
            payload: dict[str, Any] = {"op": "clipboard_get"}
        elif mode == "set":
            payload = {"op": "clipboard_set", "text": str(kwargs.get("text") or "")}
        else:
            return json.dumps({"ok": False, "error": "mode 必须为 get/set"}, ensure_ascii=False)
        payload.update({
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id or kwargs.get("session_id")),
        })
        return json.dumps(_call_worker(payload), ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_clipboard(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机剪贴板工具。"""
    return OsClipboardTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
