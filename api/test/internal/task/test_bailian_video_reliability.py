"""百炼视频任务可靠性：acks_late + 消息幂等 + outbox 占位 + 轮询保护。"""
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[3]
TASK_FILE = API_ROOT / "internal/task/bailian_video_tasks.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_generate_task_uses_acks_late():
    source = _read(TASK_FILE)
    assert "acks_late=True" in source
    assert "reject_on_worker_lost=True" in source


def test_generate_task_reuses_existing_job_for_same_message():
    source = _read(TASK_FILE)
    assert "_find_active_job_for_message" in source
    assert 'skipped": "duplicate"' in source


def test_generate_task_persists_outbox_before_submitting():
    """必须先落库占位再外调：否则提交成功后进程崩溃会完全无记录。"""
    source = _read(TASK_FILE)
    outbox = source.index("db.session.add(job)")
    submit = source.index("submitted = service.submit_task(")
    assert outbox < submit, "占位落库必须早于供应商提交"


def test_submit_failure_marks_job_failed():
    source = _read(TASK_FILE)
    assert "job.status = AiVideoJob.STATUS_FAILED" in source
    assert "_notify_failed(" in source


def test_poll_skips_jobs_without_task_id():
    """outbox 占位（task_id 为空）不能被轮询拿去查供应商。"""
    source = _read(TASK_FILE)
    assert 'if not str(job.task_id or "").strip():' in source


def test_find_active_job_handles_empty_message_id():
    from internal.task.bailian_video_tasks import _find_active_job_for_message

    class _Any:
        session = None

    assert _find_active_job_for_message(_Any(), "acc", "") is None


def test_find_active_job_swallows_query_errors():
    from internal.task.bailian_video_tasks import _find_active_job_for_message

    class _Broken:
        class session:
            @staticmethod
            def query(*args, **kwargs):
                raise RuntimeError("db down")

    assert _find_active_job_for_message(_Broken(), "acc", "msg-1") is None
