"""会话执行目标（Execution Target）唯一权威。

产品语义（2026-11-01 用户确认）：
- **Web / 手机未选设备 = 云端**：只允许云端能力（浏览器走容器 worker）；
  终端/电脑控制等本机能力必须让用户显式选择设备，禁止隐式挑默认设备。
- **显式选择设备 / 桌面客户端 = 设备执行**：只走指定设备，离线不回退云端。
- 历史后台调用（渲染/平台发布等）在未注入目标时保持 legacy auto，逐步迁移。

`ExecutionTarget` 只描述“应该在哪执行”，不负责解析 bridge；
bridge 解析统一由 `desktop_bridge_resolver` 消费本对象。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ExecutionScope = Literal["cloud", "device"]


@dataclass(frozen=True)
class ExecutionTarget:
    """一次任务/一轮对话的执行目标。"""

    scope: ExecutionScope
    device_id: str = ""

    @classmethod
    def cloud(cls) -> "ExecutionTarget":
        return cls(scope="cloud")

    @classmethod
    def device(cls, device_id: Any) -> "ExecutionTarget":
        normalized = str(device_id or "").strip()
        if not normalized:
            return cls.cloud()
        return cls(scope="device", device_id=normalized)

    @classmethod
    def from_conversation(cls, conversation: Any) -> "ExecutionTarget":
        """会话 `desktop_device_id` 是唯一事实源：NULL=云端，非空=设备。"""
        return cls.device(getattr(conversation, "desktop_device_id", "") or "")

    @property
    def is_cloud(self) -> bool:
        return self.scope == "cloud"

    @property
    def is_device(self) -> bool:
        return self.scope == "device" and bool(self.device_id)

    def to_payload(self) -> dict[str, str]:
        return {"scope": self.scope, "device_id": self.device_id}
