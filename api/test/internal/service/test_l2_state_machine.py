"""L2 状态机：僵尸自愈 + 并发防呆。

背景：`tier2.status=running` 由 `build_document_l2` 写入，正常结束才改 completed/error。
若 Celery worker 重启或任务丢失，状态会永久停在 running（历史故障）。本测试锁定：

1. 未超时的 running → 拒绝重复触发（防并发抽帧互相清理产物）；
2. 超时的 running / 缺 started_at 的 running → 视为僵尸，自愈重跑；
3. 终态记录 started_at / finished_at，便于排查耗时。
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ConflictException
from internal.service.knowledge_indexing_service import (
    _L2_RUNNING_STALE_MINUTES,
    KnowledgeIndexingService,
    ensure_l2_triggerable,
)


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) - delta).isoformat()


def _service(parse_profile, enhance=None):
    service = KnowledgeIndexingService.__new__(KnowledgeIndexingService)
    document = SimpleNamespace(id=uuid4(), parse_profile=parse_profile)
    service.get = lambda model, doc_id: document
    updates: list[dict] = []

    def _update(doc, **fields):
        updates.append(fields)
        if "parse_profile" in fields:
            doc.parse_profile = fields["parse_profile"]

    service.update = _update
    service._enhance_l2 = enhance or (lambda document, explicit_range=None: {"windows": 1})
    return service, document, updates


def test_running_within_window_is_rejected():
    """未超时的 running 重复触发必须拒绝（409），避免两个任务并发抽帧。"""
    service, document, _ = _service(
        {"tier2": {"status": "running", "started_at": _iso(timedelta(minutes=5))}}
    )

    with pytest.raises(ConflictException) as exc_info:
        service.build_document_l2(document.id)

    assert "正在进行中" in str(exc_info.value)


def test_running_stale_is_self_healed():
    """running 超过阈值视为僵尸，允许重跑并最终写 completed。"""
    stale = _iso(timedelta(minutes=_L2_RUNNING_STALE_MINUTES + 1))
    service, document, updates = _service(
        {"tier2": {"status": "running", "started_at": stale}}
    )

    result = service.build_document_l2(document.id)

    assert result["tier2"]["status"] == "completed"
    assert result["tier2"]["started_at"] != stale, "重跑必须刷新 started_at"
    assert result["tier2"]["finished_at"]
    assert updates, "至少要写 running 与 completed 两次"


def test_running_without_started_at_is_self_healed():
    """本字段随本次实现引入，旧 running 记录没有 started_at，视为僵尸。"""
    service, document, _ = _service({"tier2": {"status": "running"}})

    result = service.build_document_l2(document.id)

    assert result["tier2"]["status"] == "completed"


def test_completed_allows_rerun():
    service, document, _ = _service(
        {"tier2": {"status": "completed", "started_at": _iso(timedelta(days=1))}}
    )

    result = service.build_document_l2(document.id)

    assert result["tier2"]["status"] == "completed"


def test_running_is_persisted_before_execution():
    """先落 running（带 started_at）再执行，崩溃时才能被僵尸判定识别。"""
    seen: dict = {}

    def _enhance(document, explicit_range=None):
        seen.update(document.parse_profile["tier2"])
        return {"windows": 2}

    service, document, _ = _service({"tier2": {"status": "error"}}, enhance=_enhance)

    service.build_document_l2(document.id)

    assert seen["status"] == "running"
    assert seen["started_at"]


def test_failure_records_finished_at_and_reraises():
    def _boom(document, explicit_range=None):
        raise RuntimeError("neo4j down")

    service, document, updates = _service({}, enhance=_boom)

    with pytest.raises(RuntimeError):
        service.build_document_l2(document.id)

    last = updates[-1]["parse_profile"]["tier2"]
    assert last["status"] == "error"
    assert "neo4j down" in last["error"]
    assert last["finished_at"]


# ---------------------------------------------------------------------------
# ensure_l2_triggerable：接口层与任务层共用的单一权威前置校验
# ---------------------------------------------------------------------------


def test_ensure_triggerable_allows_no_previous_state():
    ensure_l2_triggerable({}, "doc")


def test_ensure_triggerable_allows_completed():
    ensure_l2_triggerable({"tier2": {"status": "completed"}}, "doc")


def test_ensure_triggerable_blocks_fresh_running():
    with pytest.raises(ConflictException):
        ensure_l2_triggerable(
            {"tier2": {"status": "running", "started_at": _iso(timedelta(seconds=5))}}, "doc"
        )


def test_ensure_triggerable_allows_stale_running():
    ensure_l2_triggerable(
        {"tier2": {"status": "running", "started_at": _iso(timedelta(minutes=_L2_RUNNING_STALE_MINUTES + 1))}},
        "doc",
    )


def test_ensure_triggerable_allows_running_without_timestamp():
    ensure_l2_triggerable({"tier2": {"status": "running"}}, "doc")


class _FakeTask:
    def __init__(self):
        self.calls = 0

    def delay(self, *args, **kwargs):
        self.calls += 1


def test_trigger_l2_rejects_while_running_and_does_not_dispatch(monkeypatch):
    """接口层必须在派发前拦截：否则用户看到「已触发」，实际任务被 worker 拒绝。"""
    from internal.service.knowledge_base_service import KnowledgeBaseService

    service = KnowledgeBaseService.__new__(KnowledgeBaseService)
    kb_id = uuid4()
    document = SimpleNamespace(
        id=uuid4(),
        knowledge_base_id=kb_id,
        parse_profile={"tier2": {"status": "running", "started_at": _iso(timedelta(seconds=3))}},
    )
    service.get_user_content_base = lambda kb, account: SimpleNamespace(id=kb)
    service.get = lambda model, doc_id: document
    task = _FakeTask()
    import internal.task.knowledge_l2_tasks as module

    monkeypatch.setattr(module, "build_document_l2_task", task)

    with pytest.raises(ConflictException):
        service.trigger_document_l2(kb_id, document.id, SimpleNamespace(id=uuid4()))

    assert task.calls == 0, "冲突时不得派发任务"


def test_trigger_l2_dispatches_when_completed(monkeypatch):
    from internal.service.knowledge_base_service import KnowledgeBaseService

    service = KnowledgeBaseService.__new__(KnowledgeBaseService)
    kb_id = uuid4()
    document = SimpleNamespace(
        id=uuid4(),
        knowledge_base_id=kb_id,
        parse_profile={"tier2": {"status": "completed"}},
    )
    service.get_user_content_base = lambda kb, account: SimpleNamespace(id=kb)
    service.get = lambda model, doc_id: document
    task = _FakeTask()
    import internal.task.knowledge_l2_tasks as module

    monkeypatch.setattr(module, "build_document_l2_task", task)

    result = service.trigger_document_l2(kb_id, document.id, SimpleNamespace(id=uuid4()))

    assert task.calls == 1
    assert result.get("dispatched") is True
