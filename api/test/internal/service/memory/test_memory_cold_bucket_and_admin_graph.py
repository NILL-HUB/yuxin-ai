"""冷桶与 admin 记忆图谱服务（2026-11-05）。"""
from datetime import UTC, datetime
from uuid import uuid4

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.model.memory_models import ColdStorageEntry
from internal.service.memory.cold_object_store import ColdObjectStore
from internal.service.memory.cold_storage_manager import ColdStorageManager
from internal.service.memory.memory_graph_service import MemoryGraphService


class _FakeCos:
    def __init__(self):
        self.put_calls = []
        self.objects = {}

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def get_object(self, **kwargs):
        return {"Body": self.objects[kwargs["Key"]]}

    def delete_object(self, **kwargs):
        self.objects.pop(kwargs["Key"], None)


def test_cold_object_store_put_get_with_storage_class(monkeypatch):
    store = ColdObjectStore(
        {
            "cold_bucket": "cold-1250000000",
            "region": "ap-shanghai",
            "cold_storage_class": "STANDARD_IA",
        }
    )
    fake = _FakeCos()
    store._client = fake

    assert store.put("cold-memories/u/2026/11/n.json.gz", b"payload") is True
    assert fake.put_calls[0]["StorageClass"] == "STANDARD_IA"
    assert store.get("cold-memories/u/2026/11/n.json.gz") == b"payload"
    assert store.delete("cold-memories/u/2026/11/n.json.gz") is True


def test_cold_manager_archive_uses_cold_bucket(tmp_path):
    manager = ColdStorageManager()
    fake = _FakeCos()

    class _Cold:
        prefix = "cold-memories/"

        def put(self, key, data):
            fake.objects[key] = data
            return True

    manager._cold_store = _Cold()
    manager._cold_store_checked = True
    manager._get_storage_service = lambda: (_ for _ in ()).throw(
        AssertionError("配置冷桶后不应回退主存储")
    )

    entry = ColdStorageEntry(
        node_id=str(uuid4()),
        user_id=str(uuid4()),
        weight=0.1,
        content="旧记忆",
        archived_at=datetime(2026, 11, 5, tzinfo=UTC),
    )
    key = manager.archive(entry)

    assert key and key.startswith("cold-memories/") and key.endswith(".json.gz")
    assert key in fake.objects


def test_memory_graph_service_scopes_every_query_to_owner():
    owner = MemoryOwnerKey.for_user(uuid4())
    captured = []

    class _Result:
        def __init__(self, rows=None, single=None):
            self._rows = rows or []
            self._single = single

        def data(self):
            return self._rows

        def single(self):
            return self._single

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def run(self, cypher, **params):
            captured.append((cypher, params))
            if "RETURN n, collect" in cypher:
                return _Result(single={"node": {"node_id": "n1"}, "related": []})
            if "count(n) AS node_count" in cypher and "collect(DISTINCT n)" in cypher:
                return _Result(
                    single={
                        "nodes": [{"id": "n1"}],
                        "edges": [],
                        "node_count": 1,
                    }
                )
            return _Result(rows=[{"memory_type": "episode", "node_count": 1}])

    class _Driver:
        def session(self):
            return _Session()

    service = MemoryGraphService(_Driver())
    service.clusters(owner.to_key())
    service.subgraph(owner.to_key(), "episode")
    service.detail(owner.to_key(), "n1")

    assert len(captured) == 3
    assert all("n.user_id = $user_id" in cypher for cypher, _ in captured)
    assert all(params.get("user_id") == str(owner.owner_account_id) for _, params in captured)
