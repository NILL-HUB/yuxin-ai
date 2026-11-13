"""GUI 驱动协议与注册表（平台无关的控制底座）。

设计目标：把「桌面 cua / pyautogui」与「手机 adb / 原生 agent」收在同一层，
worker 只按 `driver.name` 分发，不再写 if/else 分支；新增平台只加 driver。

协议只要求三件事：
- `capabilities()`：声明平台与支持的动作（供参数校验与提示词使用）；
- `execute(actions, ...)`：执行一批动作，返回 `{ok, backend, results, screenshot_base64?}`；
- `describe()`：人类可读描述（错误提示/日志用）。

动作词汇由**工具层统一定义**（capture/screenshot/click/tap/type/swipe/...），
平台差异在各自 driver 内收口；driver 不支持的动作要显式返回错误，不得静默忽略。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class GuiDriver(Protocol):
    name: str
    platform: str

    def capabilities(self) -> dict[str, Any]:
        ...

    def execute(self, actions: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        ...


_REGISTRY: dict[str, GuiDriver] = {}


def register_driver(driver: GuiDriver) -> None:
    """注册驱动（同名覆盖，便于测试替换）。"""
    _REGISTRY[str(driver.name)] = driver


def get_driver(name: str) -> GuiDriver | None:
    return _REGISTRY.get(str(name or "").strip().lower())


def list_drivers() -> list[dict[str, Any]]:
    return [
        {
            "name": driver.name,
            "platform": driver.platform,
            "capabilities": driver.capabilities(),
        }
        for driver in _REGISTRY.values()
    ]


def reset_registry() -> None:
    """测试用：清空注册表。"""
    _REGISTRY.clear()
