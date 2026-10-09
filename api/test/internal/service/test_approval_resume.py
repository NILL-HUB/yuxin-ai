"""审批续跑（阶段 2 轨道）测试：预授权合并、续跑上下文、双保险开关、确认钩子。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.core.agent.agents.base_agent import merge_authorized_tools
from internal.service import tool_confirmation_service as tcs
from internal.service.approval_resume_service import (
    ENV_FLAG,
    FLAG_SECTION,
    ApprovalResumeService,
)


# ------------------------------------------------------------------ 预授权合并

def test_merge_authorized_tools_dedups_and_keeps_order():
    assert merge_authorized_tools(["a", "b"], ["b", "c"]) == ["a", "b", "c"]
    assert merge_authorized_tools(None, ["x"]) == ["x"]
    assert merge_authorized_tools(["a"], None) == ["a"]
    assert merge_authorized_tools([], []) == []
    assert merge_authorized_tools([" a ", ""], ["a"]) == ["a"]


# ------------------------------------------------------------------ 续跑上下文

def test_build_resume_context_defaults_not_suspended():
    context = tcs.build_resume_context(thread_id="conv:abc", user_query="帮我改配置")

    assert context["suspended"] is False
    assert context["thread_id"] == "conv:abc"
    assert context["user_query"] == "帮我改配置"


def test_extract_user_query_takes_last_human_message():
    class _Human:
        content = "第一个诉求"

    class _Ai:
        content = "回答"

    class _Human2:
        content = "最新的诉求"

    state = {"messages": [_Human(), _Ai(), _Human2()]}

    assert tcs.extract_user_query_from_state(state) == "最新的诉求"
    assert tcs.extract_user_query_from_state({}) == ""
    assert tcs.extract_user_query_from_state(None) == ""


# ------------------------------------------------------------------ 续跑分发（双保险）

class _FakeConfig:
    def __init__(self, cfg):
        self._cfg = cfg

    def get_config(self, section):
        return self._cfg


def _confirmation(**overrides):
    base = {
        "id": uuid4(),
        "owner_account_id": uuid4(),
        "tool_name": "os_terminal",
        "conversation_id": str(uuid4()),
        "resume_context": {"suspended": True, "thread_id": "conv:abc", "user_query": "改配置"},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_maybe_resume_skips_when_not_suspended(monkeypatch):
    service = ApprovalResumeService(db=None)
    monkeypatch.setattr(
        service, "_dispatch", lambda *a, **k: pytest.fail("不应分发：未挂起")
    )

    result = service.maybe_resume(_confirmation(resume_context={"suspended": False}))

    assert result == {"resumed": False, "reason": "not_suspended"}


def test_maybe_resume_skips_when_disabled(monkeypatch):
    service = ApprovalResumeService(db=None)
    monkeypatch.setattr(service, "is_enabled", lambda: False)
    monkeypatch.setattr(service, "_dispatch", lambda *a, **k: pytest.fail("不应分发：开关关闭"))

    result = service.maybe_resume(_confirmation())

    assert result == {"resumed": False, "reason": "disabled"}


def test_maybe_resume_skips_without_conversation(monkeypatch):
    service = ApprovalResumeService(db=None)
    monkeypatch.setattr(service, "is_enabled", lambda: True)

    result = service.maybe_resume(_confirmation(conversation_id=None))

    assert result == {"resumed": False, "reason": "missing_context"}


def test_maybe_resume_dispatches_when_enabled_and_suspended(monkeypatch):
    service = ApprovalResumeService(db=None)
    monkeypatch.setattr(service, "is_enabled", lambda: True)
    dispatched = []
    monkeypatch.setattr(
        service,
        "_dispatch",
        lambda confirmation, *, conversation_id, tool_name, directive: dispatched.append(
            {"conversation_id": conversation_id, "tool_name": tool_name, "directive": directive}
        ),
    )
    confirmation = _confirmation()

    result = service.maybe_resume(confirmation)

    assert result == {"resumed": True}
    assert dispatched[0]["conversation_id"] == confirmation.conversation_id
    assert dispatched[0]["tool_name"] == "os_terminal"
    assert "os_terminal" in dispatched[0]["directive"]
    assert "改配置" in dispatched[0]["directive"]


def test_is_enabled_prefers_admin_config_then_env_then_off(monkeypatch):
    service = ApprovalResumeService(db=None)

    # admin 配置优先
    import internal.service.global_control_config_service as gccs

    monkeypatch.setattr(gccs, "GlobalControlConfigService", lambda: _FakeConfig({"enabled": True}))
    assert service.is_enabled() is True
    monkeypatch.setattr(gccs, "GlobalControlConfigService", lambda: _FakeConfig({"enabled": False}))
    assert service.is_enabled() is False

    # 无配置项 → env 兜底
    monkeypatch.setattr(gccs, "GlobalControlConfigService", lambda: _FakeConfig({}))
    monkeypatch.setenv(ENV_FLAG, "on")
    assert service.is_enabled() is True
    monkeypatch.delenv(ENV_FLAG, raising=False)
    assert service.is_enabled() is False


# ------------------------------------------------------------------ 确认钩子

def test_confirm_triggers_resume_dispatch(monkeypatch):
    confirmation = _confirmation(status="pending")
    service = tcs.ToolConfirmationService.__new__(tcs.ToolConfirmationService)
    service.db = SimpleNamespace(auto_commit=lambda: __import__("contextlib").nullcontext())
    monkeypatch.setattr(service, "_get_owned_confirmation", lambda cid, account: confirmation)
    monkeypatch.setattr(service, "_record_audit", lambda *a, **k: None)
    monkeypatch.setattr(service, "_dispatch_lifecycle_event", lambda *a, **k: None)
    monkeypatch.setattr(tcs, "notify_confirmation_resolved", lambda *a, **k: None)
    called = []
    from internal.service import approval_resume_service as ars

    monkeypatch.setattr(
        ars.ApprovalResumeService,
        "maybe_resume",
        lambda self, c: called.append(str(getattr(c, "id", ""))),
    )

    service.confirm(confirmation.id, SimpleNamespace(id=confirmation.owner_account_id))

    assert confirmation.status == "confirmed"
    assert called == [str(confirmation.id)]
