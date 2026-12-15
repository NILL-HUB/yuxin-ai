from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import NotFoundException
from internal.model import ExternalDataSource, KnowledgeDocument, KnowledgeSegment
from internal.service.external_data_source_service import ExternalDataSourceService, MockExternalConnector


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = all_result

    def filter(self, *_args, **_kwargs):
        return self

    def filter_by(self, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return list(self._all_result or [])


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []
        self.commits = 0

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()

    def add(self, value):
        self.added.append(value)

    def commit(self):
        self.commits += 1


@contextmanager
def _auto_commit():
    yield


def _fake_db(session):
    return SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())


def test_create_connection_should_bind_current_user_and_user_content_base(monkeypatch):
    account_id = uuid4()
    knowledge_base_id = uuid4()
    service = ExternalDataSourceService(db=_fake_db(_SessionStub()))
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**{"error": "", **kwargs}),
    )

    result = service.create_connection(
        account=SimpleNamespace(id=account_id),
        knowledge_base=SimpleNamespace(id=knowledge_base_id, owner_account_id=account_id, knowledge_scope="user_content"),
        source_type="github",
        source_name="GitHub Docs",
        config={"path": "docs"},
    )

    assert created[0][0] is ExternalDataSource
    assert result.owner_account_id == account_id
    assert result.knowledge_base_id == knowledge_base_id
    assert result.authorization_status == "pending"
    assert result.sync_status == "idle"


def test_create_connection_should_reject_other_user_base():
    service = ExternalDataSourceService(db=_fake_db(_SessionStub()))

    with pytest.raises(NotFoundException):
        service.create_connection(
            account=SimpleNamespace(id=uuid4()),
            knowledge_base=SimpleNamespace(id=uuid4(), owner_account_id=uuid4(), knowledge_scope="user_content"),
            source_type="notion",
            source_name="Notion",
            config={},
        )


def test_manual_sync_should_write_documents_and_update_status(monkeypatch):
    account_id = uuid4()
    data_source = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        knowledge_base_id=uuid4(),
        source_type="mock",
        source_name="Mock",
        sync_status="idle",
        authorization_status="granted",
        sync_cursor="",
        config={},
    )
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=MockExternalConnector([{"name": "doc.md", "content": "hello", "cursor": "cursor-1"}]),
    )
    created = []
    def _mock_create(model, **kwargs):
        obj = SimpleNamespace(**{"error": "", **kwargs})
        if not hasattr(obj, "id"):
            obj.id = uuid4()
        created.append((model, kwargs))
        return obj

    monkeypatch.setattr(
        service,
        "create",
        _mock_create,
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=account_id))

    assert created[0][0] is KnowledgeDocument
    assert data_source.sync_status == "success"
    assert data_source.sync_cursor == "cursor-1"
    assert result["sync_status"] == "success"
    assert result["document_count"] == 1
    assert result["segment_count"] >= 1


class _FailingExternalConnector:
    def sync(self, data_source, config=None):
        raise RuntimeError("connector unavailable")


def test_manual_sync_should_record_failed_status_and_last_error(monkeypatch):
    account_id = uuid4()
    data_source = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        knowledge_base_id=uuid4(),
        source_type="mock",
        source_name="Mock",
        sync_status="idle",
        authorization_status="granted",
        sync_cursor="",
        last_error="",
        config={},
    )
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=_FailingExternalConnector(),
    )
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**{"error": "", **kwargs}),
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=account_id))

    assert created == []
    assert data_source.sync_status == "failed"
    assert data_source.last_error == "connector unavailable"
    assert result == {
        "sync_status": "failed",
        "document_count": 0,
        "last_error": "connector unavailable",
    }


def test_manual_sync_should_hide_other_user_data_source():
    data_source = SimpleNamespace(id=uuid4(), owner_account_id=uuid4())
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=MockExternalConnector([]),
    )

    with pytest.raises(NotFoundException):
        service.manual_sync(data_source.id, SimpleNamespace(id=uuid4()))


def test_create_connection_should_persist_operation_context_in_config(monkeypatch):
    account_id = uuid4()
    service = ExternalDataSourceService(db=_fake_db(_SessionStub()))
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**{"error": "", **kwargs}),
    )

    service.create_connection(
        account=SimpleNamespace(id=account_id),
        knowledge_base=SimpleNamespace(id=uuid4(), owner_account_id=account_id, knowledge_scope="user_content"),
        source_type="github",
        source_name="GitHub",
        config={"path": "docs"},
    )

    config = created[0][1]["config"]
    assert config["operation_context"] == "user"
    assert config["path"] == "docs"


def test_manual_sync_should_persist_operation_context_in_document_and_segment_metadata(monkeypatch):
    account_id = uuid4()
    data_source = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        knowledge_base_id=uuid4(),
        source_type="mock",
        source_name="Mock",
        sync_status="idle",
        authorization_status="granted",
        sync_cursor="",
        config={},
    )
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=MockExternalConnector([{"name": "doc.md", "content": "hello"}]),
    )
    created = []

    def _mock_create(model, **kwargs):
        obj = SimpleNamespace(**{"error": "", **kwargs})
        if not hasattr(obj, "id"):
            obj.id = uuid4()
        created.append((model, kwargs))
        return obj

    monkeypatch.setattr(service, "create", _mock_create)

    service.manual_sync(data_source.id, SimpleNamespace(id=account_id))

    doc_kwargs = next(kwargs for model, kwargs in created if model is KnowledgeDocument)
    assert doc_kwargs["metadata_"]["operation_context"] == "user"
    seg_kwargs = next(kwargs for model, kwargs in created if model is KnowledgeSegment)
    assert seg_kwargs["metadata_"]["operation_context"] == "user"


def test_create_connection_should_encrypt_sensitive_config(monkeypatch):
    account_id = uuid4()
    service = ExternalDataSourceService(db=_fake_db(_SessionStub()))
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**{"error": "", **kwargs}),
    )

    service.create_connection(
        account=SimpleNamespace(id=account_id),
        knowledge_base=SimpleNamespace(id=uuid4(), owner_account_id=account_id, knowledge_scope="user_content"),
        source_type="lark",
        source_name="Lark",
        config={"app_id": "cli_x", "app_secret": "plain-secret"},
    )

    config = created[0][1]["config"]
    assert config["app_id"] == "cli_x"
    assert config["app_secret"] != "plain-secret"
    assert config["app_secret"].startswith("gAAAAA")


def test_authorize_should_persist_auth_config_encrypted(monkeypatch):
    account_id = uuid4()
    data_source = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        source_type="lark",
        authorization_status="pending",
        config={},
    )
    service = ExternalDataSourceService(db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])))

    class _Connector:
        def authorize(self, ds, auth_config, config=None):
            assert config is not None, "连接器必须收到解密后的配置"
            return "granted"

    monkeypatch.setattr(service.connector_factory, "get_connector", lambda _t: _Connector())

    service.authorize_data_source(data_source.id, SimpleNamespace(id=account_id), {"app_secret": "new-secret"})

    assert data_source.authorization_status == "granted"
    assert data_source.config["app_secret"] != "new-secret"
    assert data_source.config["app_secret"].startswith("gAAAAA")


def test_manual_sync_should_pass_decrypted_config_to_connector(monkeypatch):
    account_id = uuid4()
    from internal.service.external_data_source_credentials import encrypt_config

    data_source = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        knowledge_base_id=uuid4(),
        source_type="mock",
        source_name="Mock",
        sync_status="idle",
        authorization_status="granted",
        sync_cursor="",
        last_error="",
        config=encrypt_config({"app_secret": "plain-secret"}),
    )
    seen = {}

    class _Connector:
        def sync(self, ds, config=None):
            seen["secret"] = (config or {}).get("app_secret")
            return []

    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=_Connector(),
    )
    monkeypatch.setattr(service, "_get_knowledge_base", lambda _id: None)

    service.manual_sync(data_source.id, SimpleNamespace(id=account_id))

    assert seen["secret"] == "plain-secret"


def test_auto_sync_all_isolates_failures(monkeypatch):
    owner_id = uuid4()
    granted = SimpleNamespace(id=uuid4(), owner_account_id=owner_id, authorization_status="granted", sync_status="idle")

    # Account 查询返回 owner，避免被 auto_sync_all 跳过
    session = _SessionStub([_QueryStub(one_or_none_result=SimpleNamespace(id=owner_id))])
    service = ExternalDataSourceService(db=_fake_db(session))
    monkeypatch.setattr(service, "_list_auto_sync_candidates", lambda: [granted])
    monkeypatch.setattr(
        service,
        "manual_sync",
        lambda ds_id, account, **kw: {"sync_status": "success", "document_count": 1, "segment_count": 2},
    )

    result = service.auto_sync_all()

    assert result == {"scanned": 1, "synced": 1, "failed": 0}


def test_auto_sync_all_counts_failures_without_raising(monkeypatch):
    owner_id = uuid4()
    broken = SimpleNamespace(id=uuid4(), owner_account_id=owner_id, authorization_status="granted", sync_status="idle")

    session = _SessionStub([_QueryStub(one_or_none_result=SimpleNamespace(id=owner_id))])
    service = ExternalDataSourceService(db=_fake_db(session))
    monkeypatch.setattr(service, "_list_auto_sync_candidates", lambda: [broken])

    def _boom(ds_id, account, **kw):
        raise RuntimeError("connector down")

    monkeypatch.setattr(service, "manual_sync", _boom)

    result = service.auto_sync_all()

    assert result == {"scanned": 1, "synced": 0, "failed": 1}


# ── 外部数据源同步配额（KB-P5-C） ──────────────────────────────────────────


class _FakeQuota:
    def __init__(self, *, limit=None, raise_exc=None):
        self.limit = limit
        self.raise_exc = raise_exc
        self.consume_called = False
        self.consume_bytes = 0
        self.released = False
        self.released_bytes = 0

    def consume_quota(self, account_id, incoming_bytes, reserve_bytes=0):
        self.consume_called = True
        self.consume_bytes = incoming_bytes
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.limit is not None and incoming_bytes > self.limit:
            raise ForbiddenException("存储空间不足，请扩容")
        return incoming_bytes

    def release_usage(self, account_id, bytes_delta):
        self.released = True
        self.released_bytes = bytes_delta


def _granted_data_source(owner_id, **kw):
    base = dict(
        id=uuid4(),
        owner_account_id=owner_id,
        knowledge_base_id=uuid4(),
        source_type="mock",
        source_name="Mock",
        sync_status="idle",
        authorization_status="granted",
        sync_cursor="",
        last_error="",
        config={},
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_sync_rejects_when_quota_exceeded(monkeypatch):
    """配额不足时同步被拒且数据源标记 FAILED，不写任何文档/分段。"""
    from internal.exception import ForbiddenException

    owner_id = uuid4()
    quota = _FakeQuota(raise_exc=ForbiddenException("存储空间不足，请扩容"))
    data_source = _granted_data_source(owner_id)
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=MockExternalConnector([{"name": "a.md", "content": "你好世界"}]),
        storage_quota_service=quota,
    )
    created = []
    monkeypatch.setattr(
        service, "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**{"error": "", **kwargs}),
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert quota.consume_called is True
    assert created == []
    assert data_source.sync_status == "failed"
    assert "空间不足" in data_source.last_error
    assert result["sync_status"] == "failed"
    assert result["document_count"] == 0


def test_sync_pre_reserves_content_bytes(monkeypatch):
    """正常同步：预占字节 = 文档内容 utf-8 字节总和。"""
    owner_id = uuid4()
    quota = _FakeQuota(limit=100_000)
    data_source = _granted_data_source(owner_id)
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=MockExternalConnector([{"name": "a.md", "content": "你好"}]),
        storage_quota_service=quota,
    )
    created = []

    def _mock_create(model, **kwargs):
        obj = SimpleNamespace(**{"error": "", **kwargs})
        if not hasattr(obj, "id"):
            obj.id = uuid4()
        created.append((model, kwargs))
        return obj

    monkeypatch.setattr(service, "create", _mock_create)
    monkeypatch.setattr(service, "_index_segment_safely", lambda *a, **k: None)

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert result["sync_status"] == "success"
    assert quota.consume_called is True
    assert quota.consume_bytes == len("你好".encode("utf-8"))  # 6 bytes
    assert quota.released is False


def test_sync_releases_pre_reserved_quota_on_write_failure(monkeypatch):
    """connector 成功但写库/索引抛异常时，释放预占配额并标记 FAILED。"""
    owner_id = uuid4()
    quota = _FakeQuota(limit=100_000)
    data_source = _granted_data_source(owner_id)
    service = ExternalDataSourceService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=data_source)])),
        connector=MockExternalConnector([{"name": "boom.md", "content": "x"}]),
        storage_quota_service=quota,
    )

    def _boom_create(model, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(service, "create", _boom_create)

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert quota.consume_called is True
    assert quota.released is True
    assert quota.released_bytes == len("x".encode("utf-8"))
    assert result["sync_status"] == "failed"
    assert "db down" in result["last_error"]


def test_service_should_receive_storage_quota_service_via_injector():
    """接线保证：injector 必须真的把 StorageQuotaService 注入进来。

    配额校验以 ``self.storage_quota_service is not None`` 为开关；若构造参数
    缺少**类型注解**（injector 只按注解解析依赖），生产环境该属性恒为 None，
    配额校验被静默短路——正是「代码写完但运行时走不到」的断链。故用真实
    injector 解析依赖树断言注入生效，而非只靠测试里手工传入替身。
    """
    from injector import Injector, Module, singleton

    from internal.service.knowledge_vector_service import KnowledgeVectorService
    from internal.service.storage_quota_service import StorageQuotaService
    from pkg.sqlalchemy import SQLAlchemy

    class _Module(Module):
        def configure(self, binder):
            binder.bind(SQLAlchemy, to=SimpleNamespace(), scope=singleton)
            binder.bind(StorageQuotaService, to=StorageQuotaService, scope=singleton)
            binder.bind(KnowledgeVectorService, to=lambda: None, scope=singleton)

    service = Injector([_Module()]).get(ExternalDataSourceService)

    assert service.storage_quota_service is not None
    assert isinstance(service.storage_quota_service, StorageQuotaService)


class _SyncUpdateSession(_SessionStub):
    """外部同步幂等测试用 session：真实保存部分更新所需属性。"""

    def __init__(self, queries=None):
        super().__init__(queries)
        self.deleted = []

    def delete(self, value):
        self.deleted.append(value)


def _existing_sync_doc(content="hello", *, status="completed"):
    import hashlib

    return SimpleNamespace(
        id=uuid4(),
        metadata_={
            "external_data_source_id": "ds",
            "remote_document_id": "doc-1",
            "remote_document_name": "doc.md",
            "sync_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "sync_bytes": len(content.encode("utf-8")),
        },
        status=status,
        name="doc.md",
        character_count=len(content),
        error="",
    )


def _sync_service(monkeypatch, data_source, existing_docs, documents, quota=None):
    session = _SyncUpdateSession([_QueryStub(one_or_none_result=data_source)])

    @contextmanager
    def _committing_auto_commit():
        yield
        session.commit()

    service = ExternalDataSourceService(
        db=SimpleNamespace(session=session, auto_commit=_committing_auto_commit),
        connector=MockExternalConnector(documents),
        storage_quota_service=quota,
    )
    removed = []
    replaced = []
    monkeypatch.setattr(service, "_delete_doc_segments", lambda doc: removed.append(doc) or 0)
    monkeypatch.setattr(
        service,
        "_replace_sync_segments",
        lambda **kwargs: replaced.append(kwargs) or 2,
    )
    # 查询现有文档时返回夹具
    original_query = session.query

    def _query(*args, **kwargs):
        if len(session._queries) == 1:
            # 第一次 query 是 _get_owned_data_source；第二次起返回已有文档列表
            return original_query(*args, **kwargs)
        return _QueryStub(all_result=existing_docs)

    session.query = _query
    return service, session, removed, replaced


def test_manual_sync_is_idempotent_for_unchanged_content(monkeypatch):
    owner_id = uuid4()
    data_source = _granted_data_source(owner_id)
    existing = _existing_sync_doc("hello")
    quota = _FakeQuota(limit=100_000)
    service, session, removed, replaced = _sync_service(
        monkeypatch,
        data_source,
        [existing],
        [{"id": "doc-1", "name": "doc.md", "content": "hello"}],
        quota,
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert result["sync_status"] == "success"
    assert result["document_count"] == 1
    assert result["segment_count"] == 0
    assert removed == []
    assert replaced == []
    assert quota.consume_called is False
    assert quota.released is False
    assert session.commits >= 1


def test_manual_sync_rebuilds_document_that_was_not_completed(monkeypatch):
    owner_id = uuid4()
    data_source = _granted_data_source(owner_id)
    existing = _existing_sync_doc("hello", status="processing")
    service, _session, removed, replaced = _sync_service(
        monkeypatch,
        data_source,
        [existing],
        [{"id": "doc-1", "name": "doc.md", "content": "hello"}],
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert result["sync_status"] == "success"
    assert removed == [existing]
    assert len(replaced) == 1
    assert result["segment_count"] == 2
    assert existing.status == "completed"


def test_manual_sync_replaces_segments_and_releases_quota_when_content_shrinks(monkeypatch):
    owner_id = uuid4()
    data_source = _granted_data_source(owner_id)
    existing = _existing_sync_doc("hello world")
    quota = _FakeQuota(limit=100_000)
    service, _session, removed, replaced = _sync_service(
        monkeypatch,
        data_source,
        [existing],
        [{"id": "doc-1", "name": "doc.md", "content": "hi"}],
        quota,
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert result["sync_status"] == "success"
    assert removed == [existing]
    assert len(replaced) == 1
    assert quota.consume_called is False
    assert quota.released is True
    assert quota.released_bytes == len("hello world".encode("utf-8")) - len("hi".encode("utf-8"))


def test_manual_sync_deletes_documents_missing_remotely(monkeypatch):
    owner_id = uuid4()
    data_source = _granted_data_source(owner_id)
    existing = _existing_sync_doc("old")
    quota = _FakeQuota(limit=100_000)
    service, session, removed, replaced = _sync_service(
        monkeypatch,
        data_source,
        [existing],
        [],
        quota,
    )

    result = service.manual_sync(data_source.id, SimpleNamespace(id=owner_id))

    assert result["sync_status"] == "success"
    assert result["document_count"] == 0
    assert removed == [existing]
    assert session.deleted == [existing]
    assert replaced == []
    assert quota.released is True
    assert quota.released_bytes == len("old".encode("utf-8"))
