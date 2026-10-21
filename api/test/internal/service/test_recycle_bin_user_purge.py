"""用户回收站主动彻底删除（立即释放云端容量）单测。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

import internal.service.recycle_bin_service as service_module
from internal.exception import ValidateErrorException
from internal.service.recycle_bin_service import RecycleBinService


def _service(item):
    service = object.__new__(RecycleBinService)
    service.get_item = lambda _item_id: item
    service._check_user_owned = lambda *_args: None
    service.USER_VISIBLE_RESOURCE_TYPES = (
        "knowledge_document",
        "knowledge_base",
        "upload_file",
    )
    return service


def test_purge_user_item_releases_cloud_bytes_and_marks_expired(monkeypatch):
    item = SimpleNamespace(
        id=7,
        resource_type="knowledge_document",
        resource_name="a.txt",
        status="pending",
        snapshot={
            "upload_file": {"key": "kb/a.txt", "size": 100, "storage_backend": "cos"},
            "frames": [{"key": "frames/1.jpg", "size": 20, "storage_backend": "cos"}],
        },
    )
    service = _service(item)
    states = []
    service._persist_status = lambda item_id, **kwargs: states.append((item_id, kwargs))
    purged = []
    monkeypatch.setattr(
        service_module, "purge_resource", lambda resource_type, snapshot: purged.append((resource_type, snapshot))
    )
    monkeypatch.setattr(
        service_module,
        "db",
        SimpleNamespace(session=SimpleNamespace(commit=lambda: None)),
    )

    result = service.purge_user_item(7, uuid4())

    assert result["id"] == 7
    assert result["released_bytes"] == 120
    assert states[-1][1]["status"] == "expired"
    assert purged and purged[0][0] == "knowledge_document"


def test_purge_user_item_skips_local_bytes(monkeypatch):
    item = SimpleNamespace(
        id=8,
        resource_type="knowledge_document",
        resource_name="local.mp4",
        status="pending",
        snapshot={
            "upload_file": {
                "key": "D:/kb/local.mp4",
                "size": 999,
                "storage_backend": "desktop_local",
            }
        },
    )
    service = _service(item)
    states = []
    service._persist_status = lambda item_id, **kwargs: states.append((item_id, kwargs))
    monkeypatch.setattr(service_module, "purge_resource", lambda *_args: None)
    monkeypatch.setattr(
        service_module,
        "db",
        SimpleNamespace(session=SimpleNamespace(commit=lambda: None)),
    )

    result = service.purge_user_item(8, uuid4())
    assert result["released_bytes"] == 0
    assert states[-1][1]["status"] == "expired"


def test_purge_user_item_rejects_non_pending(monkeypatch):
    item = SimpleNamespace(id=9, status="restored", resource_type="knowledge_document")
    service = _service(item)
    with pytest.raises(ValidateErrorException):
        service.purge_user_item(9, uuid4())


def test_purge_admin_item_allows_admin_only_resource(monkeypatch):
    item = SimpleNamespace(
        id=10,
        resource_type="app",
        resource_name="某个应用",
        status="pending",
        snapshot={},
    )
    service = object.__new__(RecycleBinService)
    service.get_item = lambda _item_id: item
    states = []
    service._persist_status = lambda item_id, **kwargs: states.append((item_id, kwargs))
    monkeypatch.setattr(service_module, "purge_resource", lambda *_args: None)
    monkeypatch.setattr(
        service_module,
        "db",
        SimpleNamespace(session=SimpleNamespace(commit=lambda: None)),
    )

    admin_id = uuid4()
    result = service.purge_admin_item(10, admin_user_id=admin_id)

    assert states[-1][1]["status"] == "expired"
    assert result["released_bytes"] == 0
    assert result["admin_user_id"] == str(admin_id)


def test_persist_status_updates_by_primary_key(monkeypatch):
    updates = []

    class _Query:
        def filter(self, *_args, **_kwargs):
            return self

        def update(self, values, **_kwargs):
            updates.append(values)

    class _Session:
        def query(self, *_args, **_kwargs):
            return _Query()

        def commit(self):
            pass

    monkeypatch.setattr(
        service_module, "db", SimpleNamespace(session=_Session())
    )
    RecycleBinService._persist_status(7, status="expired", remark="done")

    assert updates == [{"remark": "done", "status": "expired"}]
