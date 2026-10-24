"""质量信号事实层：工具调用审计的真实状态映射。

历史缺陷（2026-10-24 前）：`AssistantAgentService._persist_tool_invocation_audits`
对每条工具事件硬编码 `decision="success"`，导致工具成功率恒 100%、
`BehaviorSignalCollector` 的 failed 恒 0。本文件锁定修复后的映射与接线。
"""
from uuid import uuid4

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.service.assistant_agent_service import (
    _resolve_tool_audit_decision,
    _build_tool_progress_index,
)


# ── 映射表（纯函数） ──────────────────────────────────────────────


def test_decision_success_when_progress_success():
    assert _resolve_tool_audit_decision("success", "") == ("success", "")


def test_decision_success_keeps_replayed_reason():
    # 崩溃恢复重放：执行成功，但保留 replayed 以便区分「真的跑过」与「重放」
    assert _resolve_tool_audit_decision("success", "replayed") == ("success", "replayed")


def test_decision_timeout_when_progress_error_timeout():
    assert _resolve_tool_audit_decision("error", "timeout") == ("timeout", "timeout")


def test_decision_blocked_when_progress_error_blocked():
    # 被安全策略拦截：未执行，不能算工具失败
    assert _resolve_tool_audit_decision("error", "blocked") == ("blocked", "blocked")


def test_decision_cancelled_when_progress_error_cancelled():
    assert _resolve_tool_audit_decision("error", "cancelled") == ("cancelled", "cancelled")


def test_decision_interrupted_when_progress_error_interrupted():
    assert _resolve_tool_audit_decision("error", "interrupted") == ("interrupted", "interrupted")


def test_decision_failed_for_generic_error():
    assert _resolve_tool_audit_decision("error", "") == ("failed", "error")
    assert _resolve_tool_audit_decision("error", "boom") == ("failed", "boom")


def test_decision_unknown_when_status_missing_or_running():
    assert _resolve_tool_audit_decision("", "") == ("unknown", "")
    assert _resolve_tool_audit_decision("running", "") == ("unknown", "")


# ── progress 索引 ────────────────────────────────────────────────


def _thought(event, *, event_id=None, tool="", tool_input=None, observation=""):
    event_id = event_id or uuid4()
    return AgentThought(
        id=event_id,
        task_id=uuid4(),
        event=event,
        tool=tool,
        tool_input=tool_input or {},
        observation=observation,
    )


def test_progress_index_takes_last_state_for_same_event_id():
    event_id = uuid4()
    thoughts = [
        _thought(
            QueueEvent.AGENT_PROGRESS,
            event_id=event_id,
            tool="search",
            tool_input={"progress": {"status": "running"}},
        ),
        _thought(
            QueueEvent.AGENT_PROGRESS,
            event_id=event_id,
            tool="search",
            tool_input={"progress": {"status": "error", "reason": "timeout"}},
        ),
    ]

    index = _build_tool_progress_index(thoughts)

    assert index[str(event_id)] == ("timeout", "timeout")


def test_progress_index_ignores_events_without_progress_payload():
    event_id = uuid4()
    index = _build_tool_progress_index([
        _thought(QueueEvent.AGENT_ACTION, event_id=event_id, tool="search"),
    ])
    assert index == {}


# ── 审计写入接线 ─────────────────────────────────────────────────


def _persist(monkeypatch, thoughts):
    """调用真实私有方法，拦截审计写入。"""
    from internal.service.assistant_agent_service import AssistantAgentService
    from internal.service.tool_invocation_audit_service import ToolInvocationAuditService

    calls = []

    def _capture(_self, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(ToolInvocationAuditService, "record", _capture)

    service = AssistantAgentService.__new__(AssistantAgentService)
    service._persist_tool_invocation_audits(
        account_id=uuid4(),
        conversation_id=uuid4(),
        message_id=uuid4(),
        agent_thoughts=thoughts,
    )
    return calls


def test_persist_audit_uses_timeout_decision_from_progress(monkeypatch):
    event_id = uuid4()
    calls = _persist(monkeypatch, [
        _thought(QueueEvent.AGENT_ACTION, event_id=event_id, tool="search"),
        _thought(
            QueueEvent.AGENT_PROGRESS,
            event_id=event_id,
            tool="search",
            tool_input={"progress": {"status": "error", "reason": "timeout"}},
        ),
    ])

    assert len(calls) == 1
    assert calls[0]["tool_name"] == "search"
    assert calls[0]["decision"] == "timeout"
    assert calls[0]["failure_reason"] == "timeout"


def test_persist_audit_uses_success_decision_from_progress(monkeypatch):
    event_id = uuid4()
    calls = _persist(monkeypatch, [
        _thought(QueueEvent.AGENT_ACTION, event_id=event_id, tool="search"),
        _thought(
            QueueEvent.AGENT_PROGRESS,
            event_id=event_id,
            tool="search",
            tool_input={"progress": {"status": "success"}},
        ),
    ])

    assert len(calls) == 1
    assert calls[0]["decision"] == "success"
    assert calls[0]["failure_reason"] == ""


def test_persist_audit_marks_unknown_when_progress_missing(monkeypatch):
    event_id = uuid4()
    calls = _persist(monkeypatch, [
        _thought(QueueEvent.AGENT_ACTION, event_id=event_id, tool="search"),
    ])

    assert len(calls) == 1
    assert calls[0]["decision"] == "unknown"
    assert calls[0]["failure_reason"] == ""


def test_persist_audit_does_not_double_write_progress_events(monkeypatch):
    event_id = uuid4()
    calls = _persist(monkeypatch, [
        _thought(QueueEvent.AGENT_ACTION, event_id=event_id, tool="search"),
        _thought(
            QueueEvent.AGENT_PROGRESS,
            event_id=event_id,
            tool="search",
            tool_input={"progress": {"status": "success"}},
        ),
        _thought(
            QueueEvent.AGENT_PROGRESS,
            event_id=event_id,
            tool="search",
            tool_input={"progress": {"status": "success"}},
        ),
    ])

    assert len(calls) == 1


# ── task_episode 运行时读取路径 ──────────────────────────────────


class _FetchResultStub:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _ExecuteSessionStub:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_args, **_kwargs):
        return _FetchResultStub(self._rows)


def test_collect_episodes_aggregates_outcome_and_attribution():
    from internal.service.memory.behavior_signal_collector import BehaviorSignalCollector

    session = _ExecuteSessionStub([
        ("pending", "", 3, 10, 1, 0),
        ("unresolved", "result_unacceptable", 1, 4, 2, 0),
        ("failed", "tool_failure", 2, 6, 5, 1),
    ])

    result = BehaviorSignalCollector._collect_episodes(session, {})

    assert result["total"] == 6
    assert result["by_outcome"] == {"pending": 3, "unresolved": 1, "failed": 2}
    assert result["by_attribution"] == {"result_unacceptable": 1, "tool_failure": 2}
    assert result["tool_calls"] == 20
    assert result["tool_failures"] == 8
    assert result["tool_blocked"] == 1
