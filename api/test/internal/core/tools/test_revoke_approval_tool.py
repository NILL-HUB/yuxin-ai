"""取消自动授权工具（与小钰对话即可撤销「以后直接做」）。

## 需求来源（2026-11-30 用户明确要求）

> 「如果以后勾了自动通过的选项，后面反悔想撤回、让每次再弹审批卡片，
> 那只需要和小钰说一声，小钰就可以帮他把这个永久性授权的勾取消掉，
> 他也不用看见；而且这个操作并没有小钰越权的风险，反而是锁权。」

## 为什么不需要二次确认

工具授权是「放开」权限（自动执行危险操作）；**撤销授权是「收紧」**——
最坏情况只是用户被多问一次确认卡片，不会造成任何损害。
因此本工具可直接调用，不设审批门。
"""
import importlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

# 包 __init__ 里 revoke_approval 是**函数**，遮蔽了同名子模块；
# 必须用 importlib 直接取模块对象，否则 monkeypatch 字符串路径解析到函数上。
_MODULE = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.approval_tools.revoke_approval"
)

from internal.core.tools.builtin_tools.providers.approval_tools.revoke_approval import (
    RevokeApprovalTool,
)


def _tool(account_id="acc-1"):
    return RevokeApprovalTool(account_id=account_id)


def test_revoke_all_clears_tool_and_consequence_grants(monkeypatch):
    """scope=all：同时清工具级与后果级授权。"""
    tool = _tool()

    revoked = []
    grant_service = MagicMock()
    grant_service.list_grants.return_value = [
        {"tool_name": "browser_action"},
        {"tool_name": "os_file_task"},
    ]
    grant_service.revoke.side_effect = lambda _aid, name: revoked.append(name) or True

    reviewer = MagicMock()
    reviewer.get_grants.return_value = {"delete": True, "read": True, "spend_money": False}
    cleared = {}
    reviewer.set_grants.side_effect = lambda _aid, patch: cleared.update(patch)

    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: SimpleNamespace(id=uuid4()))
    fake_injector = SimpleNamespace(
        get=lambda cls: grant_service if "ToolGrant" in str(cls) else reviewer
    )
    monkeypatch.setattr("app.http.module.injector", fake_injector, raising=False)

    result = json.loads(tool._revoke(scope="all", tool_name="", consequence=""))

    assert result["ok"] is True
    assert revoked == ["browser_action", "os_file_task"]
    # spend_money 不在可撤销集合（本就不可授权），不应出现
    assert cleared == {"delete": False, "read": False}
    assert result["revoked_tools"] == 2
    assert "delete" in result["revoked_consequences"]


def test_revoke_all_when_nothing_granted(monkeypatch):
    """本来就没有自动授权时，明确告知用户（而不是假装撤销了）。"""
    tool = _tool()
    grant_service = MagicMock()
    grant_service.list_grants.return_value = []
    reviewer = MagicMock()
    reviewer.get_grants.return_value = {}

    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        "app.http.module.injector",
        SimpleNamespace(get=lambda cls: grant_service if "ToolGrant" in str(cls) else reviewer),
        raising=False,
    )

    result = json.loads(tool._revoke(scope="all", tool_name="", consequence=""))

    assert result["ok"] is True
    assert "本来就没有" in result["message"]


def test_revoke_consequence(monkeypatch):
    """scope=consequence：只撤销指定后果类别。"""
    tool = _tool()
    grant_service = MagicMock()
    reviewer = MagicMock()
    reviewer.get_grants.return_value = {"delete": True}
    cleared = {}
    reviewer.set_grants.side_effect = lambda _aid, patch: cleared.update(patch)

    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        "app.http.module.injector",
        SimpleNamespace(get=lambda cls: grant_service if "ToolGrant" in str(cls) else reviewer),
        raising=False,
    )

    result = json.loads(tool._revoke(scope="consequence", tool_name="", consequence="delete"))

    assert result["ok"] is True
    assert cleared == {"delete": False}


def test_revoke_consequence_rejects_invalid_kind(monkeypatch):
    tool = _tool()
    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        "app.http.module.injector",
        SimpleNamespace(get=lambda cls: MagicMock()),
        raising=False,
    )

    result = json.loads(tool._revoke(scope="consequence", tool_name="", consequence="spend_money"))
    assert result["ok"] is False
    assert "哪一类操作" in result["message"]


def test_revoke_tool_without_name_lists_existing(monkeypatch):
    """scope=tool 但没给工具名 → 列出当前有哪些，让模型接着问用户。"""
    tool = _tool()
    grant_service = MagicMock()
    grant_service.list_grants.return_value = [
        {"tool_name": "browser_action"},
        {"tool_name": "os_file_task"},
    ]
    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        "app.http.module.injector",
        SimpleNamespace(get=lambda cls: grant_service),
        raising=False,
    )

    result = json.loads(tool._revoke(scope="tool", tool_name="", consequence=""))

    assert result["ok"] is False
    assert result["granted_tools"] == ["browser_action", "os_file_task"]
    assert "哪一类" in result["message"]


def test_revoke_tool_by_name(monkeypatch):
    tool = _tool()
    grant_service = MagicMock()
    grant_service.revoke.return_value = True
    reviewer = MagicMock()
    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        "app.http.module.injector",
        SimpleNamespace(get=lambda cls: grant_service if "ToolGrant" in str(cls) else reviewer),
        raising=False,
    )

    result = json.loads(tool._revoke(scope="tool", tool_name="browser_action", consequence=""))

    assert result["ok"] is True
    grant_service.revoke.assert_called_once()


def test_missing_account_returns_error(monkeypatch):
    tool = _tool()
    monkeypatch.setattr(_MODULE, "_load_account", lambda _aid: None)
    result = json.loads(tool._revoke(scope="all", tool_name="", consequence=""))
    assert result["ok"] is False
    assert "找不到当前账号" in result["message"]
