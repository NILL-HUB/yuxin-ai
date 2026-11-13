"""GUI 驱动层（平台无关）：协议、注册表与内置驱动。"""

from .adb_driver import (
    OBSERVATION_ACTIONS,
    SUPPORTED_ACTIONS,
    AdbDriver,
    AdbError,
    parse_hierarchy,
    resolve_adb_path,
)
from .annotate import annotate_png
from .base import GuiDriver, get_driver, list_drivers, register_driver, reset_registry

__all__ = [
    "GuiDriver",
    "get_driver",
    "list_drivers",
    "register_driver",
    "reset_registry",
    "AdbDriver",
    "AdbError",
    "parse_hierarchy",
    "resolve_adb_path",
    "annotate_png",
    "SUPPORTED_ACTIONS",
    "OBSERVATION_ACTIONS",
]
