"""内置工具目录注册守卫。

两类 provider 的登记方式不同，混用会导致启动期 dynamic_import 失败：

- **目录式**（account_tools）：模块级同名工厂 + `positions.yaml` + 工具 YAML，
  必须登记 `providers.yaml`，由 `BuiltinToolSyncService` 同步到 DB 镜像表；
- **工厂式**（goal_tool）：需要按账号注入依赖的 `create_*_tools(account_id=...)`，
  由调用方运行时手动挂载，**不得**登记 `providers.yaml` / `positions.yaml`
  （目录加载器按模块级同名函数导入，工厂式会被判缺失并整批跳过）。
"""
from pathlib import Path

import yaml

from internal.lib.helper import dynamic_import

PROVIDERS_DIR = (
    Path(__file__).resolve().parents[4] / "internal" / "core" / "tools" / "builtin_tools" / "providers"
)
PROVIDERS_YAML = PROVIDERS_DIR / "providers.yaml"

ACCOUNT_TOOLS = (
    "account_get_settings",
    "account_set_theme",
    "account_update_profile",
    "account_change_email",
    "account_change_password",
)


def _provider_names() -> set[str]:
    data = yaml.safe_load(PROVIDERS_YAML.read_text(encoding="utf-8")) or []
    return {str(item.get("name") or "") for item in data}


def test_account_tools_provider_is_registered_and_loadable():
    assert "account_tools" in _provider_names(), "account_tools 未登记 providers.yaml，全新部署会缺账号设置工具"
    positions = yaml.safe_load(
        (PROVIDERS_DIR / "account_tools" / "positions.yaml").read_text(encoding="utf-8")
    )
    assert tuple(positions) == ACCOUNT_TOOLS

    module_path = "internal.core.tools.builtin_tools.providers.account_tools"
    for name in ACCOUNT_TOOLS:
        factory = dynamic_import(module_path, name)
        tool = factory(account_id="guard-check")
        assert tool.name == name


def test_goal_tool_is_factory_mounted_not_catalog_registered():
    assert "goal_tool" not in _provider_names(), (
        "goal_tool 是工厂式 provider，登记目录会导致 builtin_provider_manager "
        "按模块级函数导入失败并跳过整个 provider"
    )
    assert not (PROVIDERS_DIR / "goal_tool" / "positions.yaml").exists()

    from internal.core.tools.builtin_tools.providers.goal_tool.goal import create_goal_tools

    assert [tool.name for tool in create_goal_tools(account_id="guard-check")] == [
        "create_goal",
        "list_goals",
        "update_goal_progress",
    ]
