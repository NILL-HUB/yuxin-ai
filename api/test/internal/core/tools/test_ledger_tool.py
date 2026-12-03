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


class TestLedgerRangeAndGrouping:
    """区间统计与按月聚合（真实用户会问「这三个月哪类花最多」）。"""

    def _tool(self, monkeypatch, items):
        import importlib

        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.ledger_tool.ledger"
        )

        monkeypatch.setattr(mod, "_read", lambda account: list(items))
        monkeypatch.setattr(mod, "_write", lambda account, data: None)
        return mod.ledger(account_id="acc-1")

    def test_custom_range_filters_by_date(self, monkeypatch):
        import json

        items = [
            {"id": "a", "amount_cents": 1000, "category": "餐饮", "note": "", "occurred_on": "2026-08-25"},
            {"id": "b", "amount_cents": 2000, "category": "餐饮", "note": "", "occurred_on": "2026-10-10"},
            {"id": "c", "amount_cents": 3000, "category": "交通", "note": "", "occurred_on": "2026-11-01"},
        ]
        tool = self._tool(monkeypatch, items)
        out = json.loads(tool._run(action="query", start_date="2026-09-01", end_date="2026-10-31"))
        assert out["ok"] is True
        assert out["count"] == 1
        assert out["total_yuan"] == 20.0

    def test_by_month_groups_and_excludes_income(self, monkeypatch):
        import json

        items = [
            {"id": "a", "amount_cents": 5000, "category": "餐饮", "note": "", "occurred_on": "2026-09-02"},
            {"id": "b", "amount_cents": 7000, "category": "交通", "note": "", "occurred_on": "2026-09-20"},
            {"id": "c", "amount_cents": 200000, "category": "工资", "note": "", "occurred_on": "2026-09-01"},
            {"id": "d", "amount_cents": 9000, "category": "购物", "note": "", "occurred_on": "2026-10-05"},
        ]
        tool = self._tool(monkeypatch, items)
        out = json.loads(tool._run(action="query", start_date="2026-01-01", end_date="2026-12-31"))
        assert out["by_month"]["2026-09"]["_total"] == 120.0  # 工资不计入
        assert out["by_month"]["2026-10"]["_total"] == 90.0

    def test_category_filter_and_limit(self, monkeypatch):
        import json
        from datetime import datetime

        # 日期必须跟着「今天」走：`action=list` 默认按当前月过滤，
        # 写死 "2026-11-01" 会让这个测试只在 11 月通过（2026-12-04 实测已失败）。
        today = datetime.now().strftime("%Y-%m-%d")
        items = [
            {"id": f"i{i}", "amount_cents": 100 * i, "category": "餐饮", "note": "", "occurred_on": today}
            for i in range(1, 8)
        ] + [{"id": "x", "amount_cents": 9999, "category": "交通", "note": "", "occurred_on": today}]
        tool = self._tool(monkeypatch, items)
        out = json.loads(tool._run(action="list", category="餐饮", limit=3))
        assert out["count"] == 7
        assert len(out["recent"]) == 3


class TestLedgerUpdate:
    """改错账：用户高频（记错金额/类别/日期）。"""

    def _tool(self, monkeypatch, items):
        import importlib

        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.ledger_tool.ledger"
        )
        state = {"items": list(items), "written": None}
        monkeypatch.setattr(mod, "_read", lambda account: list(state["items"]))
        monkeypatch.setattr(mod, "_write", lambda account, data: state.__setitem__("written", list(data)))
        return mod.ledger(account_id="acc-1"), state, mod

    def test_update_by_entry_id(self, monkeypatch):
        import json

        items = [{"id": "l-1", "amount_cents": 3800, "category": "餐饮", "note": "午饭", "occurred_on": "2026-11-20"}]
        tool, state, _ = self._tool(monkeypatch, items)
        out = json.loads(tool._run(action="update", entry_id="l-1", amount=45))
        assert out["ok"] is True
        assert out["updated"]["amount_yuan"] == 45.0
        assert state["written"][0]["amount_cents"] == 4500

    def test_update_without_id_matches_by_note_keyword(self, monkeypatch):
        import json

        items = [
            {"id": "l-1", "amount_cents": 3800, "category": "餐饮", "note": "午饭 牛肉面", "occurred_on": "2026-11-20"},
            {"id": "l-2", "amount_cents": 1200, "category": "交通", "note": "地铁", "occurred_on": "2026-11-20"},
        ]
        tool, state, _ = self._tool(monkeypatch, items)
        # 「把午饭那笔改成 45」：note 作为匹配关键词，amount 只作新值
        out = json.loads(tool._run(action="update", note="午饭", amount=45))
        assert out["ok"] is True
        assert out["updated"]["id"] == "l-1"
        assert out["updated"]["amount_yuan"] == 45.0

    def test_update_ambiguous_requires_confirmation(self, monkeypatch):
        import json

        items = [
            {"id": "l-1", "amount_cents": 3800, "category": "餐饮", "note": "午饭", "occurred_on": "2026-11-20"},
            {"id": "l-2", "amount_cents": 3800, "category": "餐饮", "note": "晚饭", "occurred_on": "2026-11-19"},
        ]
        tool, _, _ = self._tool(monkeypatch, items)
        out = json.loads(tool._run(action="update", note="饭", amount=45))
        assert out["ok"] is False
        assert "多条" in out["error"]
        assert len(out["candidates"]) == 2


class TestLedgerMatchAmount:
    """按金额搜索（「38 块那笔」这类定位，避免反复翻页）。"""

    def _tool(self, monkeypatch, items):
        import importlib

        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.ledger_tool.ledger"
        )
        monkeypatch.setattr(mod, "_read", lambda account: list(items))
        monkeypatch.setattr(mod, "_write", lambda account, data: None)
        return mod.ledger(account_id="acc-1")

    def test_match_amount_filters(self, monkeypatch):
        import json

        items = [
            {"id": "a", "amount_cents": 3800, "category": "餐饮", "note": "午饭", "occurred_on": "2026-09-10"},
            {"id": "b", "amount_cents": 4500, "category": "餐饮", "note": "晚饭", "occurred_on": "2026-09-11"},
            {"id": "c", "amount_cents": 3800, "category": "交通", "note": "打车", "occurred_on": "2026-10-01"},
        ]
        tool = self._tool(monkeypatch, items)
        out = json.loads(tool._run(action="list", match_amount=38, limit=10))
        assert out["count"] == 2
        assert all(round(i["amount_yuan"], 2) == 38.0 for i in out["recent"])


def test_missing_action_is_rejected_not_defaulted_to_add():
    """漏传 action 必须拒绝执行，不能默认成 add。

    2026-12-04 AB 实测缺陷：用户问「这个月买书一共花了多少」，模型漏传 action，
    工具因 `action` 默认值 "add" 静默写入一条重复的「午饭」记录——查询变成了新增，
    用户账本被污染，且模型不会察觉。
    """
    tool = _tool()
    result = json.loads(tool._run(amount=20, note="午饭"))

    assert result["ok"] is False
    assert "action" in result["error"]

    # 关键断言：账本里不能出现任何记录
    summary = json.loads(tool._run(action="query", period="month"))
    assert summary["count"] == 0
    assert summary["total_yuan"] == 0.0


def test_empty_string_action_is_rejected():
    tool = _tool()
    result = json.loads(tool._run(action="", amount=20))

    assert result["ok"] is False
    assert "action" in result["error"]
