"""百炼视频任务单测：异步提交 + 轮询回调状态机（2026-10-13 改造）。

覆盖要点：
- 提交任务只做秒级提交并落一行 `ai_video_job`，**不等待出片**（旧实现会把 worker 绑 25~55 分钟）；
- 轮询任务：pending/running 不误判、succeeded 才下载入库回填、failed/expired 都通知用户；
- 轮询租约：刚查过的作业本轮跳过（beat 重叠时不重复查询/重复下载）。
"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from internal.model import AiVideoJob
from internal.task import bailian_video_tasks as tasks


class _FakeSelf:
    max_retries = 0


def _invoke(task, self_obj, *args, **kwargs):
    """以显式 self 调用 Celery 任务体（模块级任务对象是 Proxy，直调会左移参数）。"""
    raw = getattr(task.run, "__func__", task.run)
    return raw(self_obj, *args, **kwargs)


class _Session:
    """最小 DB 会话替身：add/commit/rollback + query(...).filter(...).one_or_none()。"""

    def __init__(self, *, existing=None, jobs=None):
        self.added: list = []
        self.commits = 0
        self.rollbacks = 0
        self._existing = existing
        self._jobs = list(jobs or [])

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def query(self, model):
        outer = self

        class _Q:
            wanted_id = None

            def filter(self, *args, **kwargs):
                # 只有 `AiVideoJob.id == <id>` 才当作按 id 重查（_reattach）；
                # provider/task_id 等其它过滤条件不影响替身的匹配口径
                for arg in args:
                    left = getattr(arg, "left", None)
                    if getattr(left, "key", None) != "id":
                        continue
                    value = getattr(getattr(arg, "right", None), "value", None)
                    if value is not None:
                        self.wanted_id = value
                return self

            def order_by(self, *args, **kwargs):
                return self

            def limit(self, *args, **kwargs):
                return self

            def one_or_none(self):
                if self.wanted_id is not None:
                    for item in outer._jobs:
                        if str(item.id) == str(self.wanted_id):
                            return item
                    return None
                if outer._jobs:
                    return outer._jobs[0]
                return outer._existing

            def all(self):
                return outer._jobs

        return _Q()


def _install(monkeypatch, *, session, service):
    monkeypatch.setattr(tasks, "_load_service", lambda: service)
    monkeypatch.setattr(tasks, "_load_db", lambda: SimpleNamespace(session=session))
    monkeypatch.setattr(tasks, "_load_account", lambda account_id: SimpleNamespace(id=account_id))


# ── 提交阶段 ────────────────────────────────────────────────────────────────


def test_submit_task_creates_job_and_returns_without_waiting(monkeypatch):
    session = _Session()
    service = SimpleNamespace(
        submit_task=lambda **kw: {"task_id": "task-abc", "model": "wan2.7-t2v"}
    )
    _install(monkeypatch, session=session, service=service)

    out = _invoke(
        tasks.bailian_video_generate_task, _FakeSelf(),
        "夕阳下的麦田", "麦田成片", "wan2.7-t2v", 3, "720P", "16:9", "", "acc-1",
        message_id="m-1", conversation_id="c-1",
    )

    assert out["task_id"] == "task-abc"
    assert out["status"] == AiVideoJob.STATUS_SUBMITTED
    job = session.added[0]
    assert job.task_id == "task-abc"
    assert job.status == AiVideoJob.STATUS_SUBMITTED
    assert job.message_id == "m-1" and job.conversation_id == "c-1"
    # outbox 语义（2026-11-20 改造）：先落库占位（commit#1），提交成功后回填
    # task_id 再提交（commit#2）。旧实现是"提交后才落库"的单 commit。
    assert session.commits == 2
    # 提交阶段不下载、不入库（那是轮询阶段的职责）
    assert not hasattr(service, "download_task")


def test_submit_task_reuses_existing_job_on_duplicate_task_id(monkeypatch):
    """同一 task_id 重复提交（唯一索引冲突）→ 回滚并复用既有作业，不重复计费回填。"""
    existing = SimpleNamespace(id="job-1", task_id="task-abc", status=AiVideoJob.STATUS_RUNNING)
    session = _Session(existing=existing)

    original_commit = session.commit

    def _commit():
        # outbox 占位 commit（第 1 次）要成功；回填 task_id 的 commit（第 2 次）
        # 才模拟唯一索引冲突。旧替身"每次 commit 都抛"对应的是单 commit 旧实现。
        if session.commits == 0:
            original_commit()
            return
        session.commits += 1
        raise RuntimeError("duplicate key")

    session.commit = _commit
    service = SimpleNamespace(submit_task=lambda **kw: {"task_id": "task-abc", "model": "m"})
    _install(monkeypatch, session=session, service=service)

    out = _invoke(
        tasks.bailian_video_generate_task, _FakeSelf(),
        "prompt", "n", "m", 0, "", "", "", "acc-1",
    )

    assert out == {"job_id": "job-1", "task_id": "task-abc", "status": AiVideoJob.STATUS_RUNNING}
    assert session.rollbacks == 1


# ── 轮询阶段 ────────────────────────────────────────────────────────────────


def _job(**kwargs):
    base = {
        "id": "job-1",
        "account_id": "acc-1",
        "task_id": "task-abc",
        "name": "成片",
        "status": AiVideoJob.STATUS_SUBMITTED,
        "created_at": datetime.now(UTC).replace(tzinfo=None),
        "updated_at": datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5),
        "message_id": "m-1",
        "conversation_id": "c-1",
        "error": "",
        "document_id": None,
        "finished_at": None,
        "attempts": 0,
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_poll_skips_jobs_within_lease(monkeypatch):
    """刚查过的作业本轮跳过（租约）：beat 重叠时不重复查询/重复下载。"""
    session = _Session(jobs=[])  # 查询本身按租约过滤，替身直接返回空
    service = SimpleNamespace(query_task=lambda task_id: pytest.fail("不应查询"))
    _install(monkeypatch, session=session, service=service)

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert out == {"polled": 0}


def test_poll_pending_keeps_job_running_without_notification(monkeypatch):
    job = _job()
    session = _Session(jobs=[job])
    service = SimpleNamespace(query_task=lambda task_id: {"status": "pending"})
    _install(monkeypatch, session=session, service=service)
    notified: list = []
    monkeypatch.setattr(tasks, "_notify_failed", lambda **kw: notified.append(kw))

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert out == {"polled": 1, "progressed": 0}
    assert job.status == AiVideoJob.STATUS_SUBMITTED
    assert notified == []
    assert session.commits == 1  # 仅刷新租约


def test_poll_marks_running_status(monkeypatch):
    job = _job()
    session = _Session(jobs=[job])
    service = SimpleNamespace(query_task=lambda task_id: {"status": "running"})
    _install(monkeypatch, session=session, service=service)

    _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert job.status == AiVideoJob.STATUS_RUNNING


def test_poll_success_downloads_stores_and_backfills(monkeypatch):
    job = _job()
    session = _Session(jobs=[job])
    downloaded: list = []
    stored: list = []
    backfilled: list = []

    def _download(task_id, dest):
        downloaded.append((task_id, str(dest)))
        from pathlib import Path

        Path(dest).write_bytes(b"x" * 4096)
        return Path(dest)

    service = SimpleNamespace(
        query_task=lambda task_id: {"status": "succeeded", "video_url": "https://cdn/v.mp4"},
        download_task=_download,
        store_video=lambda **kw: (
            stored.append(kw) or {"document_id": "doc-9", "artifact": {"url": "/a.mp4"}}
        ),
    )
    _install(monkeypatch, session=session, service=service)
    monkeypatch.setattr(
        "internal.task.video_edit_tasks._notify_artifact",
        lambda **kw: backfilled.append(kw),
    )

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert out == {"polled": 1, "progressed": 1}
    assert downloaded and downloaded[0][0] == "task-abc"
    assert stored and stored[0]["name"] == "成片"
    assert job.status == AiVideoJob.STATUS_SUCCEEDED
    assert job.document_id == "doc-9"
    assert job.finished_at is not None
    assert backfilled and backfilled[0]["message_id"] == "m-1"


def test_poll_failure_notifies_user_with_reason(monkeypatch):
    job = _job()
    session = _Session(jobs=[job])
    service = SimpleNamespace(
        query_task=lambda task_id: {"status": "failed", "message": "内容不合规"}
    )
    _install(monkeypatch, session=session, service=service)
    notified: list = []
    monkeypatch.setattr(tasks, "_notify_failed", lambda **kw: notified.append(kw))

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert out == {"polled": 1, "progressed": 1}
    assert job.status == AiVideoJob.STATUS_FAILED
    assert "内容不合规" in job.error
    assert notified and "内容不合规" in notified[0]["error_message"]


def test_poll_expires_stale_job_instead_of_waiting_forever(monkeypatch):
    job = _job(created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=4))
    session = _Session(jobs=[job])
    service = SimpleNamespace(query_task=lambda task_id: pytest.fail("超期作业不应再查询"))
    _install(monkeypatch, session=session, service=service)
    notified: list = []
    monkeypatch.setattr(tasks, "_notify_failed", lambda **kw: notified.append(kw))

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert out == {"polled": 1, "progressed": 1}
    assert job.status == AiVideoJob.STATUS_EXPIRED
    assert notified and "超期" in notified[0]["error_message"]


def test_poll_isolates_single_job_failure(monkeypatch):
    """单个作业异常不阻断其它作业（回滚后继续）。"""
    good = _job(id="job-good")
    bad = _job(id="job-bad", task_id="task-bad")
    session = _Session(jobs=[bad, good])

    def _query(task_id):
        if task_id == "task-bad":
            raise RuntimeError("网络抖动")
        return {"status": "pending"}

    service = SimpleNamespace(query_task=_query)
    _install(monkeypatch, session=session, service=service)

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 10)

    assert out["polled"] == 2
    assert session.rollbacks == 1
    assert bad.status == AiVideoJob.STATUS_SUBMITTED  # 未被误判


def test_poll_retries_download_then_fails_with_readable_reason(monkeypatch):
    """下载失败按**次数预算**收敛：抖动可自愈，硬错误不会无限重试。

    实测教训：下载参数写错时旧实现每 60s 重试一次、用户要等 3 小时超期才收到失败。
    """
    job = _job()
    session = _Session(jobs=[job])
    attempts = {"n": 0}

    def _download(task_id, dest):
        attempts["n"] += 1
        raise RuntimeError("网络抖动")

    service = SimpleNamespace(
        query_task=lambda task_id: {"status": "succeeded"},
        download_task=_download,
        store_video=lambda **kw: pytest.fail("下载失败不应入库"),
    )
    _install(monkeypatch, session=session, service=service)
    notified: list = []
    monkeypatch.setattr(tasks, "_notify_failed", lambda **kw: notified.append(kw))

    # 第 1、2 次：仅累计次数并保留非终态（可自愈的抖动不应立刻判失败）
    for expected_attempts in (1, 2):
        assert _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 5) == {"polled": 1, "progressed": 0}
        assert job.attempts == expected_attempts
        assert job.status != AiVideoJob.STATUS_FAILED
        assert notified == []

    # 第 3 次：达上限 → 判失败并通知（原因可读）
    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 5)
    assert out == {"polled": 1, "progressed": 1}
    assert job.status == AiVideoJob.STATUS_FAILED
    assert "取回视频失败（第 3 次）" in job.error
    assert notified and "取回视频失败" in notified[0]["error_message"]


def test_reattach_requeries_job_before_state_change(monkeypatch):
    """入库路径会 remove scoped session（BaseService.auto_commit），此后改状态必须先重查。

    实测缺陷：detached 对象上的 `job.status = ...` + commit **静默写不进库** →
    作业永远停在 running、每分钟重复下载并重复入库（实测产生 3 份重复成品）。
    """
    job = _job()
    session = _Session(jobs=[job])
    service = SimpleNamespace(
        query_task=lambda task_id: {"status": "succeeded"},
        download_task=lambda task_id, dest: None,
        store_video=lambda **kw: {"document_id": "doc-1", "artifact": {"url": "/a.mp4"}},
    )
    _install(monkeypatch, session=session, service=service)
    monkeypatch.setattr("internal.task.video_edit_tasks._notify_artifact", lambda **kw: None)

    out = _invoke(tasks.poll_ai_video_jobs, _FakeSelf(), 5)

    assert out == {"polled": 1, "progressed": 1}
    assert job.status == AiVideoJob.STATUS_SUCCEEDED
    assert job.document_id == "doc-1"
