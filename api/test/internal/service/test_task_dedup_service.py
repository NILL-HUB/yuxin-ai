"""TaskDedupService：自我指涉查询不应触发定时任务建议。"""

from __future__ import annotations

from unittest.mock import MagicMock

from internal.service.task_dedup_service import TaskDedupService


def test_self_referential_memory_query_never_suggests_schedule(monkeypatch):
    """重复问「你记得我在做…」不代表想定时执行，必须直接跳过。"""
    service = TaskDedupService()
    query = MagicMock()
    monkeypatch.setattr(
        "internal.service.task_dedup_service.db.session.query",
        query,
    )

    assert service.check_suggestion(
        account_id="acc", app_id="app", query="你记得我在做抄经视频吗？"
    ) is None
    query.assert_not_called()
