"""回收站条目体积与账号级上限。

- 删除时把快照里的云端字节（主文件 + 帧，排除 desktop_local）写入 size_bytes；
- 账号回收站超上限时按最旧优先彻底销毁旧条目腾空间；
- 单条自身超过上限时不入站（直接物理删除），返回 oversize_purged。
"""
from types import SimpleNamespace

from internal.service import recycle_bin_service
from internal.service.recycle_bin_service import RecycleBinService


class _CapQuery:
    def __init__(self, item=None):
        self.item = item
        self.updated = None

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def first(self):
        return self.item

    def update(self, values, synchronize_session=False):
        self.updated = values
        return 1


class _Session:
    def __init__(self, item=None):
        self.item = item
        self.added = []
        self.commits = 0

    def query(self, *_args, **_kwargs):
        return _CapQuery(self.item)

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        return None

    def commit(self):
        self.commits += 1


def _snapshot(size: int, backend: str = "local"):
    return {
        "main": {
            "id": "resource-1",
            "key": "resources/file.bin",
            "size": size,
            "storage_backend": backend,
        }
    }


def test_delete_resource_writes_size_bytes(monkeypatch):
    session = _Session()
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(
        recycle_bin_service, "snapshot_resource", lambda *_a, **_k: _snapshot(2048)
    )
    monkeypatch.setattr(
        recycle_bin_service, "physical_delete_resource", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        RecycleBinService, "_resolve_account_recycle_cap", lambda self, _acc: None
    )

    result = RecycleBinService().delete_resource(
        resource_type="upload_file",
        resource_id="resource-1",
        deleted_by="00000000-0000-0000-0000-000000000001",
        deleted_by_type="user",
    )

    assert result.ok is True
    assert result.entered is True
    assert result.size_bytes == 2048
    item = session.added[0]
    assert item.size_bytes == 2048


def test_delete_resource_over_cap_enters_then_purges_immediately(monkeypatch):
    session = _Session()
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(
        recycle_bin_service, "snapshot_resource", lambda *_a, **_k: _snapshot(5000)
    )
    deleted: list = []
    monkeypatch.setattr(
        recycle_bin_service,
        "physical_delete_resource",
        lambda resource_type, resource_id, key="": deleted.append(resource_id),
    )
    purged: list = []
    monkeypatch.setattr(
        recycle_bin_service,
        "purge_resource",
        lambda resource_type, snapshot: purged.append(resource_type),
    )
    monkeypatch.setattr(
        RecycleBinService, "_resolve_account_recycle_cap", lambda self, _acc: 1000
    )

    result = RecycleBinService().delete_resource(
        resource_type="upload_file",
        resource_id="resource-1",
        deleted_by="00000000-0000-0000-0000-000000000001",
        deleted_by_type="user",
    )

    assert result.ok is True
    assert result.entered is False
    assert result.oversize_purged is True
    assert deleted == ["resource-1"]
    # 必须经 purge 释放底层对象与配额（不能只物理删 DB 行）
    assert purged == ["upload_file"]
    recycle_items = [
        obj for obj in session.added if getattr(obj, "__tablename__", "") == "recycle_bin"
    ]
    assert len(recycle_items) == 1 and recycle_items[0].size_bytes == 5000
    assert any(
        getattr(obj, "__tablename__", "") == "audit_log" for obj in session.added
    )


def test_delete_resource_purges_oldest_to_make_room(monkeypatch):
    old_item = SimpleNamespace(
        id=7,
        resource_type="upload_file",
        resource_id="old-file",
        size_bytes=900,
        snapshot={},
    )
    session = _Session(item=old_item)
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(
        recycle_bin_service, "snapshot_resource", lambda *_a, **_k: _snapshot(200)
    )
    monkeypatch.setattr(
        recycle_bin_service, "physical_delete_resource", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        RecycleBinService, "_resolve_account_recycle_cap", lambda self, _acc: 1000
    )
    monkeypatch.setattr(
        RecycleBinService, "_pending_recycle_bytes", staticmethod(lambda _acc: 900)
    )
    purged: list = []
    monkeypatch.setattr(
        recycle_bin_service,
        "purge_resource",
        lambda resource_type, snapshot: purged.append(resource_type),
    )

    result = RecycleBinService().delete_resource(
        resource_type="upload_file",
        resource_id="new-file",
        deleted_by="00000000-0000-0000-0000-000000000001",
        deleted_by_type="user",
    )

    assert purged == ["upload_file"]
    assert result.purged_item_ids == [7]
    assert result.auto_purged_bytes == 900
    # 新条目仍然入站
    assert result.entered is True
    assert session.added[-1].size_bytes == 200


class _SweepQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def group_by(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def all(self):
        return self.rows


class _SweepSession:
    def __init__(self, rows):
        self.rows = rows

    def query(self, *_args, **_kwargs):
        return _SweepQuery(self.rows)


def test_enforce_account_caps_only_touches_over_cap_accounts(monkeypatch):
    session = _SweepSession([("acc-1", 5000), ("acc-2", 100)])
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))
    caps = {"acc-1": 1000, "acc-2": 1000}
    monkeypatch.setattr(
        RecycleBinService,
        "_resolve_account_recycle_cap",
        lambda self, account_id: caps.get(str(account_id)),
    )
    calls: list[dict] = []

    def fake_make_room(self, **kwargs):
        calls.append(kwargs)
        return [1, 2], 800

    monkeypatch.setattr(RecycleBinService, "_make_room_for_recycle", fake_make_room)
    notifications: list[dict] = []
    monkeypatch.setattr(
        RecycleBinService,
        "_notify_recycle_auto_purged",
        staticmethod(lambda **kwargs: notifications.append(kwargs)),
    )

    result = RecycleBinService().enforce_account_caps()

    assert len(calls) == 1
    assert calls[0]["account_id"] == "acc-1"
    assert calls[0]["incoming_bytes"] == 0
    assert notifications == [
        {
            "account_id": "acc-1",
            "purged_count": 2,
            "freed_bytes": 800,
            "cap_bytes": 1000,
        }
    ]
    assert result == {"accounts": 1, "purged": 2, "freed_bytes": 800}


def test_enforce_account_caps_skips_when_auto_purge_disabled(monkeypatch):
    session = _SweepSession([("acc-1", 5000)])
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(
        RecycleBinService, "_resolve_account_recycle_cap", lambda self, _acc: None
    )
    monkeypatch.setattr(
        RecycleBinService,
        "_make_room_for_recycle",
        lambda self, **_kwargs: (_ for _ in ()).throw(AssertionError("不应清理")),
    )

    result = RecycleBinService().enforce_account_caps()

    assert result == {"accounts": 0, "purged": 0, "freed_bytes": 0}


def test_recycle_bin_config_defaults():
    from internal.service.global_control_config_service import DEFAULT_CONFIGS

    cfg = DEFAULT_CONFIGS["recycle_bin"]
    assert cfg["auto_purge_enabled"] is True
    assert cfg["account_cap_percent"] == 20
    assert cfg["account_cap_max_bytes"] == 20 * 1024 ** 3
    assert cfg["account_cap_min_bytes"] == 1 * 1024 ** 3
