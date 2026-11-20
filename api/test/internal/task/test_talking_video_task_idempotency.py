"""口播视频任务幂等与可靠性配置。

背景（2026-11-20）：任务带预扣计费 + 用户可见产物；默认 acks_late=False 时
worker 重启会静默丢消息 → 预扣不退、用户永远等不到视频。改为 acks_late=True 后
必须保证重复投递安全：任务开头用 already_settled 幂等跳过。
"""
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[3]
TASK_FILE = API_ROOT / "internal/task/talking_video_tasks.py"
BILLING_FILE = API_ROOT / "internal/service/talking_video_billing_service.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_task_uses_acks_late():
    source = _read(TASK_FILE)
    assert "acks_late=True" in source
    assert "reject_on_worker_lost=True" in source


def test_task_checks_already_settled_before_generating():
    source = _read(TASK_FILE)
    assert "already_settled(billing_task_id)" in source
    assert 'skipped": "already_settled"' in source


def test_billing_service_exposes_already_settled():
    source = _read(BILLING_FILE)
    assert "def already_settled(" in source
    assert "BillingUsageEvent.task_id" in source
    assert "source_type == DIGITAL_HUMAN_SOURCE" in source


def test_already_settled_returns_false_for_empty_task_id():
    from internal.service.talking_video_billing_service import already_settled

    assert already_settled("") is False


def test_already_settled_handles_query_failure_gracefully():
    """查询失败按未结算处理，不能阻止正常生成。"""

    class _BrokenSession:
        def query(self, *args, **kwargs):
            raise RuntimeError("db down")

    from internal.service.talking_video_billing_service import already_settled

    assert already_settled("task-1", session=_BrokenSession()) is False
