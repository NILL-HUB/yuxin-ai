"""用量汇总的回收站分类与按知识库拆分。"""
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from internal.service.storage_quota_service import StorageQuotaService


class _ScalarQuery:
    def __init__(self, value):
        self.value = value

    def filter(self, *_args, **_kwargs):
        return self

    def scalar(self):
        return self.value


class _ScalarSession:
    def __init__(self, value):
        self.value = value

    def query(self, *_args, **_kwargs):
        return _ScalarQuery(self.value)


def _service(session=None):
    return StorageQuotaService(db=SimpleNamespace(session=session or _ScalarSession(0)))


def test_recycle_bytes_reads_pending_sum():
    service = _service(_ScalarSession(321))
    assert service._recycle_bytes(uuid4()) == 321


def test_usage_summary_exposes_recycle_bucket(monkeypatch):
    service = _service()
    monkeypatch.setattr(service, "resolve_total_quota_bytes", lambda _acc: 1000)
    monkeypatch.setattr(service, "get_used_bytes", lambda _acc: 400)
    monkeypatch.setattr(
        service,
        "_collect_usage_breakdown",
        lambda *_a, **_k: (
            {
                "cloud_file_center": {"bytes": 100},
                "cloud_knowledge": {"bytes": 100},
            },
            {"cloud_file_center": 1, "cloud_knowledge": 1},
        ),
    )
    monkeypatch.setattr(service, "_recycle_bytes", lambda _acc: 150)

    summary = service.get_usage_summary(uuid4())

    assert summary["cloud"]["recycle_bytes"] == 150
    assert summary["cloud"]["other_bytes"] == 50
    assert summary["cloud"]["unaccounted_bytes"] == 0


class _KBQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def count(self):
        return len(self.rows)

    def order_by(self, *_args, **_kwargs):
        return self

    def offset(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def all(self):
        return self.rows


class _Mappings:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _ExecuteResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return _Mappings(self.rows)


class _KBSession:
    def __init__(self, kb_rows, stat_rows):
        self.kb_rows = kb_rows
        self.stat_rows = stat_rows
        self.executed = []

    def query(self, *_args, **_kwargs):
        return _KBQuery(self.kb_rows)

    def execute(self, statement, params):
        self.executed.append(params)
        return _ExecuteResult(self.stat_rows)


def test_list_knowledge_base_usage_merges_stats_and_marks_shared():
    kb_id = uuid4()
    kb_rows = [
        SimpleNamespace(
            id=kb_id,
            name="A 库",
            storage_location="cloud",
            created_at=datetime(2026, 10, 1),
        )
    ]
    stat_rows = [
        {
            "kb_id": str(kb_id),
            "cloud_bytes": 1024,
            "cloud_file_count": 2,
            "shared_bytes": 512,
            "shared_file_count": 1,
            "local_bytes": 0,
            "local_file_count": 0,
        }
    ]
    session = _KBSession(kb_rows, stat_rows)
    service = _service(session)

    result = service.list_knowledge_base_usage(
        uuid4(), page=1, page_size=20, device_id="dev-1"
    )

    assert result["total_record"] == 1
    assert result["total_pages"] == 1
    assert result["attribution_rule"] == "file_center_first_earliest_kb"
    item = result["items"][0]
    assert item["id"] == str(kb_id)
    assert item["name"] == "A 库"
    assert item["cloud_bytes"] == 1024
    assert item["shared_bytes"] == 512
    assert item["cloud_file_count"] == 2
    assert session.executed[0]["device_id"] == "dev-1"
    assert "{" in session.executed[0]["kb_ids"]


def test_list_knowledge_base_usage_empty_page_skips_stats_query():
    session = _KBSession([], [])
    service = _service(session)

    result = service.list_knowledge_base_usage(uuid4())

    assert result["items"] == []
    assert result["total_record"] == 0
    assert session.executed == []
