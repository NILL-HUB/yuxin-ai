"""本机工具池成员清单的自动守卫。

## 为什么需要（2026-12-09 实测事故）

`LOCAL_DEVICE_TOOL_NAMES`（`tool_pool_entity.py`）决定**云端会话装配时剔除哪些工具**。
它是一份手写清单，注释写着「与 providers/host_os 对齐」——但 `os_elevated`
（2026-12-03 新增）漏登记了。

后果：云端会话（execution_target=cloud）里，其他 13 个本机工具都被正确过滤，
**只有 os_elevated 能漏进来**。实测「读取 C 盘 Windows 目录下有多少个文件」时，
模型申请本机命令能力，拿到的是 `os_elevated`（按需提权），于是给用户弹了一个
「按需提权（管理员权限）」审批——用户完全不知道为什么要提权。

这就是「清单靠人肉维护 → 新增工具漏登记 → 云端静默不剔除」的失效模式。
本守卫遍历 host_os 目录自动比对，新增工具忘了登记会直接失败。
"""

from pathlib import Path

import pytest
import yaml

from internal.entity.tool_pool_entity import (
    LOCAL_DEVICE_TOOL_NAMES,
    LOCAL_DEVICE_POOL,
)


def _host_os_tool_names() -> set[str]:
    """从 providers/host_os 目录的 yaml 里读出全部工具名（真实清单）。"""
    base = (
        Path(__file__).resolve().parents[3]
        / "internal"
        / "core"
        / "tools"
        / "builtin_tools"
        / "providers"
        / "host_os"
    )
    names: set[str] = set()
    for path in base.glob("*.yaml"):
        if path.name == "positions.yaml":
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001 - 坏 yaml 由别的测试负责
            continue
        name = str(data.get("name") or "").strip()
        if name:
            names.add(name)
    return names


class TestLocalDevicePoolMembership:
    def test_every_host_os_tool_is_registered(self):
        """host_os 下的每个工具都必须出现在本机池清单里。

        漏一个 = 云端会话不剔除它 = 模型能申请到「本机工具」却执行不了
        （或像 os_elevated 那样弹出莫名其妙的提权审批）。
        """
        actual = _host_os_tool_names()
        registered = set(LOCAL_DEVICE_TOOL_NAMES)
        missing = sorted(actual - registered)
        assert not missing, (
            f"host_os 工具未登记进 LOCAL_DEVICE_TOOL_NAMES：{missing}。"
            "新增本机工具必须同步该清单，否则云端会话不会剔除它。"
        )

    def test_no_phantom_entries(self):
        """清单里的 os_* 条目必须真实存在（防止删工具后留死名）。"""
        actual = _host_os_tool_names()
        registered = {n for n in LOCAL_DEVICE_TOOL_NAMES if n.startswith("os_")}
        phantom = sorted(registered - actual)
        assert not phantom, f"清单里有不存在的 host_os 工具：{phantom}"

    @pytest.mark.parametrize(
        "name",
        ["os_terminal", "os_file_task", "os_elevated", "os_workspace_scope"],
    )
    def test_critical_tools_registered(self, name):
        """关键工具的点名断言（报错时比集合差更易读）。"""
        assert name in LOCAL_DEVICE_TOOL_NAMES

    def test_non_device_tools_not_registered(self):
        """云端沙箱能跑的工具不得进本机池（否则云端被误剔除）。"""
        registered = set(LOCAL_DEVICE_TOOL_NAMES)
        for name in ("execute_code", "browser_action", "web_search"):
            assert name not in registered, f"{name} 云端可用，不应进本机池"

    def test_pool_definition_shape(self):
        assert LOCAL_DEVICE_POOL["name"] == "local_device"
        assert LOCAL_DEVICE_POOL["visible_to_user"] is False
