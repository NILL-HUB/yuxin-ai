import json
import importlib

from internal.core.tools.builtin_tools.providers.todo_tool.todo import (
    TodoTool,
    _resolve_board,
)


def _patch_store(monkeypatch):
    module = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.todo_tool.todo"
    )
    monkeypatch.setattr(module, "_store", lambda: None)
    module._MEMORY_STORE.clear()


def test_todo_create_list_complete(monkeypatch):
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    created = json.loads(tool._run(action="create", board_id="task-1", task="写报告"))
    assert created["ok"] is True
    task_id = created["item"]["id"]

    completed = json.loads(
        tool._run(action="complete", board_id="task-1", task_id=task_id)
    )
    assert completed["ok"] is True
    assert completed["item"]["status"] == "completed"

    listing = json.loads(tool._run(action="list", board_id="task-1"))
    assert listing["count"] == 1
    assert listing["items"][0]["task"] == "写报告"


def test_todo_update_and_delete(monkeypatch):
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    created = json.loads(tool._run(action="create", board_id="task-2", task="旧标题"))
    task_id = created["item"]["id"]

    updated = json.loads(
        tool._run(action="update", board_id="task-2", task_id=task_id, task="新标题", status="in_progress")
    )
    assert updated["item"]["task"] == "新标题"
    assert updated["item"]["status"] == "in_progress"

    deleted = json.loads(tool._run(action="delete", board_id="task-2", task_id=task_id))
    assert deleted["deleted"] == task_id
    assert json.loads(tool._run(action="list", board_id="task-2"))["count"] == 0


def test_todo_errors(monkeypatch):
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    assert json.loads(tool._run(action="create", task=""))["ok"] is False
    assert json.loads(tool._run(action="complete", board_id="b", task_id="missing"))["ok"] is False
    assert json.loads(tool._run(action="bad", board_id="b"))["ok"] is False


def test_todo_is_persisted_across_calls(monkeypatch):
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    created = json.loads(tool._run(action="create", board_id="task-3", task="第一项"))
    listing = json.loads(tool._run(action="list", board_id="task-3"))
    assert listing["items"][0]["id"] == created["item"]["id"]


# ---------------------------------------------------------------------------
# 账号隔离 / 跨会话共享（本次修复的核心语义）
# ---------------------------------------------------------------------------
def test_board_is_derived_from_account_not_model(monkeypatch):
    _patch_store(monkeypatch)
    # 两个「会话」= 两个工具实例；只要账号一致，写入即互相可见（模型不参与隔离键）
    writer = TodoTool(account_id="acc-1")
    reader = TodoTool(account_id="acc-1")
    json.loads(writer._run(action="create", task="明天买牛奶"))
    listing = json.loads(reader._run(action="list"))
    assert listing["count"] == 1
    assert listing["items"][0]["task"] == "明天买牛奶"


def test_board_isolated_between_accounts(monkeypatch):
    _patch_store(monkeypatch)
    a = TodoTool(account_id="acc-A")
    b = TodoTool(account_id="acc-B")
    json.loads(a._run(action="create", task="A 的待办"))
    assert json.loads(b._run(action="list"))["count"] == 0
    assert json.loads(a._run(action="list"))["count"] == 1


def test_board_suffix_separates_lists_within_account(monkeypatch):
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    json.loads(tool._run(action="create", board_id="购物", task="牛奶"))
    json.loads(tool._run(action="create", board_id="工作", task="周报"))
    assert json.loads(tool._run(action="list", board_id="购物"))["count"] == 1
    assert json.loads(tool._run(action="list", board_id="工作"))["count"] == 1
    assert json.loads(tool._run(action="list"))["count"] == 0


def test_resolve_board_normalizes_suffix():
    assert _resolve_board("acc-1", "") == "account:acc-1"
    assert _resolve_board("acc-1", " 购物 ") == "account:acc-1:购物"
    assert _resolve_board("acc-1", "a/b:c") == "account:acc-1:a-b-c"
    assert _resolve_board("", "") == "shared"
    assert _resolve_board("", "工作") == "shared:工作"
    # 超长清单名截断，避免击穿缓存键长度
    assert len(_resolve_board("acc-1", "x" * 200)) <= len("account:acc-1:") + 32


def test_factory_passes_account_id():
    """工厂必须把运行时 account_id 透传给实例（历史缺陷：return TodoTool() 丢弃参数）。"""
    from internal.core.tools.builtin_tools.providers.todo_tool.todo import (
        todo as todo_factory,
    )

    tool = todo_factory(account_id="acct-9")
    assert tool.account_id == "acct-9"


def test_bulk_replace_requires_confirmation_when_deleting_many(monkeypatch):
    """整体替换删 ≥3 条时必须先确认（防「全部清空」被单轮直接执行）。

    实测 2026-11-21：用户说「把待办全部清空」→ 模型传 todos=[] + merge=false，
    单轮清掉 27 条，事后才说不可逆。工具层必须硬拦截，不能只靠提示词。
    """
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    for i in range(4):
        tool._run(action="create", board_id="gate", task=f"任务{i}")

    blocked = json.loads(tool._run(board_id="gate", todos=[], merge=False))
    assert blocked["ok"] is False
    assert blocked["needs_confirmation"] is True
    assert blocked["removed_count"] == 4
    # 未确认时数据必须原样保留
    assert json.loads(tool._run(action="list", board_id="gate"))["count"] == 4

    allowed = json.loads(
        tool._run(board_id="gate", todos=[], merge=False, confirm_bulk_replace=True)
    )
    assert allowed["ok"] is True
    assert json.loads(tool._run(action="list", board_id="gate"))["count"] == 0


def test_bulk_replace_small_change_not_gated(monkeypatch):
    """少量增删（<3 条）不打断常规批量写入。"""
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    tool._run(action="create", board_id="small", task="保留A")
    tool._run(action="create", board_id="small", task="保留B")

    result = json.loads(
        tool._run(
            board_id="small",
            todos=[{"content": "保留A", "status": "pending"}, {"content": "新增C", "status": "pending"}],
            merge=False,
        )
    )
    # 两条无 id 的新数组 → 删除 2 条（保留A/B 都无 id 匹配）→ 恰好低于阈值
    assert result["ok"] is True


def test_bulk_merge_mode_never_gated(monkeypatch):
    """merge=true（按 id 更新+追加）不做删除，不触发确认。"""
    _patch_store(monkeypatch)
    tool = TodoTool(account_id="acc-1")
    for i in range(4):
        tool._run(action="create", board_id="mergeboard", task=f"任务{i}")

    result = json.loads(
        tool._run(board_id="mergeboard", todos=[{"content": "追加一条", "status": "pending"}], merge=True)
    )
    assert result["ok"] is True
    assert json.loads(tool._run(action="list", board_id="mergeboard"))["count"] == 5
