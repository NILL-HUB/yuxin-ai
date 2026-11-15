"""stall 状态迁移（等待审批不算无进展）。"""
from internal.task.assistant_agent_tasks import _stall_transition


def test_marks_stalled_only_after_threshold_without_approval():
    assert (
        _stall_transition(
            idle_seconds=901,
            stalled=False,
            has_pending_confirmation=False,
            threshold=900,
        )
        is True
    )


def test_does_not_repeat_marking():
    assert (
        _stall_transition(
            idle_seconds=2000,
            stalled=True,
            has_pending_confirmation=False,
            threshold=900,
        )
        is None
    )


def test_clears_stall_when_progress_resumes():
    assert (
        _stall_transition(
            idle_seconds=10,
            stalled=True,
            has_pending_confirmation=False,
            threshold=900,
        )
        is False
    )


def test_pending_confirmation_clears_false_positive():
    """等待用户审批不算无进展：即使 idle 超阈值也不能报 stalled。"""
    assert (
        _stall_transition(
            idle_seconds=5000,
            stalled=True,
            has_pending_confirmation=True,
            threshold=900,
        )
        is False
    )


def test_pending_confirmation_keeps_quiet_when_not_stalled():
    assert (
        _stall_transition(
            idle_seconds=5000,
            stalled=False,
            has_pending_confirmation=True,
            threshold=900,
        )
        is None
    )
