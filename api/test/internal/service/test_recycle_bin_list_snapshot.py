"""回收站列表不加载完整快照（大知识库快照可达数十 MB）。

历史缺陷：列表查询 ``query(RecycleBin)`` 会加载全部列（含 JSONB snapshot），
且序列化层又读一次 snapshot 取 device_info——单页 20 个大知识库条目即可造成
明显内存与延迟。现改为列表 defer(snapshot)，device_info 走 JSONB 路径单独取。
"""
from datetime import datetime
from types import SimpleNamespace

from internal.schema.recycle_bin_schema import RecycleBinItemSchema
from internal.service import recycle_bin_service
from internal.service.recycle_bin_service import RecycleBinService


class _ListQuery:
    def __init__(self, items):
        self.items = items
        self.options_called = False

    def filter(self, *_args, **_kwargs):
        return self

    def options(self, *_args, **_kwargs):
        self.options_called = True
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def offset(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def count(self):
        return len(self.items)

    def all(self):
        return self.items


class _ListSession:
    def __init__(self, items):
        self.query_obj = _ListQuery(items)

    def query(self, *_args, **_kwargs):
        return self.query_obj


class _DeviceQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return self.rows


class _DeviceSession:
    def __init__(self, rows):
        self.rows = rows

    def query(self, *_args, **_kwargs):
        return _DeviceQuery(self.rows)


def _item(**overrides):
    base = {
        "id": 1,
        "resource_type": "knowledge_base",
        "resource_id": "kb-1",
        "resource_key": "kb-1",
        "resource_name": "示例库",
        "deleted_by": None,
        "deleted_by_type": "user",
        "deleted_at": datetime(2026, 10, 27, 12, 0, 0),
        "retention_days": 7,
        "expire_at": datetime(2026, 11, 3, 12, 0, 0),
        "status": "pending",
        "remark": "",
        "snapshot": {},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_list_items_defers_snapshot(monkeypatch):
    item = _item()
    session = _ListSession([item])
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))

    result = RecycleBinService().list_items(page=1, page_size=20, status="pending")

    assert session.query_obj.options_called is True
    assert result["items"] == [item]
    # 非 os_file 条目不应触发 device_info 查询
    assert item.device_info is None


def test_list_user_items_defers_snapshot(monkeypatch):
    item = _item()
    session = _ListSession([item])
    monkeypatch.setattr(recycle_bin_service, "db", SimpleNamespace(session=session))

    result = RecycleBinService().list_user_items(
        account_id="00000000-0000-0000-0000-000000000001",
        page=1,
        page_size=20,
        status="pending",
    )

    assert session.query_obj.options_called is True
    assert result["items"] == [item]


def test_attach_device_info_reads_snapshot_path_only_for_os_file(monkeypatch):
    service = RecycleBinService()
    kb_item = _item(id=1, resource_type="knowledge_base")
    os_item = _item(id=2, resource_type="os_file")
    monkeypatch.setattr(
        recycle_bin_service,
        "db",
        SimpleNamespace(session=_DeviceSession([(2, {"ip": "10.0.0.8", "name": "NILL"})])),
    )

    service._attach_device_info([kb_item, os_item])

    assert kb_item.device_info is None
    assert os_item.device_info == {"ip": "10.0.0.8", "name": "NILL"}


def test_item_schema_uses_preloaded_device_info_without_snapshot():
    item = _item(resource_type="os_file", device_info={"ip": "127.0.0.1"})

    data = RecycleBinItemSchema().dump(item)

    assert data["device_info"] == {"ip": "127.0.0.1"}


def test_get_item_fills_device_info_from_snapshot(monkeypatch):
    item = _item(
        resource_type="os_file",
        snapshot={"device_info": {"ip": "10.0.0.9", "name": "NILL"}},
    )

    class _OneQuery:
        def filter(self, *_args, **_kwargs):
            return self

        def one_or_none(self):
            return item

    monkeypatch.setattr(
        recycle_bin_service,
        "db",
        SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_k: _OneQuery())),
    )

    got = RecycleBinService().get_item(1)

    assert got.device_info == {"ip": "10.0.0.9", "name": "NILL"}
