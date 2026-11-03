"""周期任务推进下一次执行时间：不能从 last_run_at 得出已过去的时间。"""

from datetime import datetime
from types import SimpleNamespace

import internal.service.schedule_task_service as schedule_module
from internal.service.schedule_task_service import ScheduleTaskService


class _Service(ScheduleTaskService):
    def __init__(self):
        pass

    def update(self, task, **kwargs):
        return kwargs


def test_cron_next_run_advances_from_scan_time(monkeypatch):
    monkeypatch.setattr(
        schedule_module, "_utcnow_naive", lambda: datetime(2026, 11, 3, 6, 18, 30)
    )
    service = _Service()
    task = SimpleNamespace(
        trigger_type="cron",
        cron_expression="0 * * * * *",
        interval_config={},
        next_run_at=datetime(2026, 11, 3, 6, 18),
        last_run_at=datetime(2026, 11, 3, 6, 18, 5),
    )

    result = service.advance_next_run(task)

    assert result["next_run_at"] == datetime(2026, 11, 3, 6, 19)


def test_interval_next_run_advances_from_scan_time(monkeypatch):
    monkeypatch.setattr(
        schedule_module, "_utcnow_naive", lambda: datetime(2026, 11, 3, 6, 18, 30)
    )
    service = _Service()
    task = SimpleNamespace(
        trigger_type="interval",
        cron_expression="",
        interval_config={"unit": "minute", "every": 1},
        next_run_at=datetime(2026, 11, 3, 6, 18),
        last_run_at=datetime(2026, 11, 3, 6, 18, 5),
    )

    result = service.advance_next_run(task)

    assert result["next_run_at"] == datetime(2026, 11, 3, 6, 19)
