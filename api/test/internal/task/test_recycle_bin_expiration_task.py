"""回收站到期销毁任务：销毁与记录清理必须成对执行。

历史断链：celery 任务只调用 ``purge_expired``（销毁底层对象并标 expired），
从不调用 ``cleanup_expired_records``；expired 行与其 JSONB 快照只能在用户/
管理员手动点「一键清理」时删除，长期无人操作则回收站表无界增长。
"""
from internal.service.recycle_bin_service import RecycleBinService
from internal.task import recycle_bin_tasks


def test_expiration_task_uses_purge_and_cleanup(monkeypatch):
    calls: dict = {}

    def fake_purge_and_cleanup(self, **kwargs):
        calls.update(kwargs)
        return {"purged": 2, "failed": 0, "total": 2, "cleaned": 2}

    monkeypatch.setattr(
        RecycleBinService, "purge_and_cleanup_expired", fake_purge_and_cleanup
    )
    cap_calls: list[str] = []

    def fake_enforce_caps(self):
        cap_calls.append("called")
        return {"accounts": 1, "purged": 3, "freed_bytes": 1024}

    monkeypatch.setattr(RecycleBinService, "enforce_account_caps", fake_enforce_caps)

    result = recycle_bin_tasks.run_recycle_bin_expiration()

    assert calls == {"limit": RecycleBinService.PURGE_BATCH_LIMIT}
    assert cap_calls == ["called"]
    assert result["cleaned"] == 2
    assert result["cap_enforcement"]["purged"] == 3


def test_purge_and_cleanup_forwards_limit_and_cleans(monkeypatch):
    service = RecycleBinService()
    forwarded: dict = {}

    def fake_purge_expired(self, **kwargs):
        forwarded.update(kwargs)
        return {"purged": 1, "failed": 0, "total": 1}

    monkeypatch.setattr(RecycleBinService, "purge_expired", fake_purge_expired)
    monkeypatch.setattr(
        RecycleBinService, "cleanup_expired_records", lambda self, **kwargs: 4
    )

    result = service.purge_and_cleanup_expired(limit=50)

    assert forwarded["limit"] == 50
    assert result["cleaned"] == 4


def test_purge_batch_limit_is_positive():
    assert RecycleBinService.PURGE_BATCH_LIMIT > 0
