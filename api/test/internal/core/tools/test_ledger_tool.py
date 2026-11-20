"""个人记账工具测试（账号隔离 / 金额精度 / 汇总 / 校验）。"""

import json
import importlib

import pytest

from internal.core.tools.builtin_tools.providers.ledger_tool.ledger import LedgerTool


@pytest.fixture(autouse=True)
def _patch_store(monkeypatch):
    module = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.ledger_tool.ledger"
    )
    monkeypatch.setattr(module, "_store", lambda: None)
    module._MEMORY_STORE.clear()
    yield


def _tool(account_id: str = "acc-1") -> LedgerTool:
    return LedgerTool(account_id=account_id)


def test_add_and_month_summary():
    tool = _tool()
    result = json.loads(tool._run(action="add", amount=35.5, category="餐饮", note="午饭牛肉面"))
    assert result["ok"] is True
    assert result["entry"]["amount_yuan"] == 35.5
    summary = json.loads(tool._run(action="query", period="month"))
    assert summary["ok"] is True
    assert summary["total_yuan"] == 35.5
    assert summary["by_category"]["餐饮"] == 35.5
    assert summary["count"] == 1


def test_amount_precision_and_validation():
    tool = _tool()
    json.loads(tool._run(action="add", amount=0.1))
    json.loads(tool._run(action="add", amount=0.2))
    summary = json.loads(tool._run(action="query", period="month"))
    # 浮点累加 0.1+0.2 会得到 0.30000000000000004；分存储保证精确
    assert summary["total_yuan"] == 0.3

    assert json.loads(tool._run(action="add", amount=0))["ok"] is False
    assert json.loads(tool._run(action="add", amount="abc"))["ok"] is False
    assert json.loads(tool._run(action="add", amount=20_000_000))["ok"] is False
    assert json.loads(tool._run(action="add", amount=10, occurred_on="2026/01/01"))["ok"] is False


def test_category_alias_and_default():
    tool = _tool()
    json.loads(tool._run(action="add", amount=12, category="打车"))
    json.loads(tool._run(action="add", amount=8, note="没写类别"))
    summary = json.loads(tool._run(action="query", period="month"))
    assert summary["by_category"].get("交通") == 12
    assert summary["by_category"].get("其他") == 8


def test_delete_entry():
    tool = _tool()
    created = json.loads(tool._run(action="add", amount=66, category="购物"))
    entry_id = created["entry"]["id"]
    deleted = json.loads(tool._run(action="delete", entry_id=entry_id))
    assert deleted["ok"] is True
    summary = json.loads(tool._run(action="query", period="month"))
    assert summary["count"] == 0
    assert json.loads(tool._run(action="delete", entry_id="missing"))["ok"] is False


def test_account_isolation():
    a = _tool("acc-A")
    b = _tool("acc-B")
    json.loads(a._run(action="add", amount=100, category="餐饮"))
    assert json.loads(a._run(action="query"))["count"] == 1
    assert json.loads(b._run(action="query"))["count"] == 0


def test_period_filter_excludes_other_days():
    tool = _tool()
    json.loads(tool._run(action="add", amount=50, occurred_on="2020-01-05"))
    json.loads(tool._run(action="add", amount=30))
    month = json.loads(tool._run(action="query", period="month"))
    assert month["total_yuan"] == 30
    all_time = json.loads(tool._run(action="query", period="all"))
    assert all_time["total_yuan"] == 80
    assert all_time["count"] == 2


def test_list_returns_recent_only():
    tool = _tool()
    for index in range(7):
        json.loads(tool._run(action="add", amount=10 + index, category="餐饮"))
    listing = json.loads(tool._run(action="list"))
    assert listing["count"] == 7
    assert len(listing["recent"]) == 5


def test_factory_passes_account_id():
    """工厂必须把运行时 account_id 透传给实例（否则所有账号落 shared 键）。"""
    from internal.core.tools.builtin_tools.providers.ledger_tool.ledger import (
        ledger as ledger_factory,
    )

    tool = ledger_factory(account_id="acct-9")
    assert tool.account_id == "acct-9"
    tool_without = ledger_factory()
    assert tool_without.account_id == ""
