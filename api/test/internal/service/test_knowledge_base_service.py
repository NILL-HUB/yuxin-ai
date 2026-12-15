from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ForbiddenException, NotFoundException
from internal.model import ExternalDataSource, KnowledgeBase, UserMemory
from internal.service.knowledge_base_service import KnowledgeBaseService


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = [] if all_result is None else all_result

    def filter(self, *_args, **_kwargs):
        return self

    def filter_by(self, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return self._all_result


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()


@contextmanager
def _auto_commit():
    yield


def _fake_db(session):
    return SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())


def _new_service(session=None):
    return KnowledgeBaseService(
        db=_fake_db(session or _SessionStub()),
        retrieval_service=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )


def test_admin_user_context_should_create_user_content_for_own_account(monkeypatch):
    account_id = uuid4()
    admin_user_id = uuid4()
    service = _new_service(_SessionStub([_QueryStub(one_or_none_result=None)]))
    created = []
    monkeypatch.setattr(service, "create", lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**kwargs))

    result = service.create_user_content_base(
        name="个人资料库",
        account=SimpleNamespace(id=account_id),
        admin_user=SimpleNamespace(id=admin_user_id, account_id=account_id),
        operation_context="user",
        created_from="manual_upload",
    )

    assert result.knowledge_scope == "user_content"
    assert result.owner_account_id == account_id
    assert result.owner_admin_user_id is None
    assert result.operation_context == "user"
    assert created[0][0] is KnowledgeBase


def test_admin_config_context_should_create_system_base_with_admin_owner(monkeypatch):
    admin_user_id = uuid4()
    service = _new_service(_SessionStub([_QueryStub(one_or_none_result=None)]))
    monkeypatch.setattr(service, "create", lambda _model, **kwargs: SimpleNamespace(**kwargs))

    result = service.create_system_base(
        name="系统级操作知识",
        admin_user=SimpleNamespace(id=admin_user_id),
        created_from="admin_config",
    )

    assert result.knowledge_scope == "system"
    assert result.owner_account_id is None
    assert result.owner_admin_user_id == admin_user_id
    assert result.operation_context == "admin"
    assert result.visibility_scope == "internal"


def test_regular_user_should_not_create_system_base():
    service = _new_service()

    with pytest.raises(ForbiddenException):
        service.create_system_base(name="非法系统库", admin_user=None, created_from="manual_upload")


def test_user_should_not_read_other_user_content():
    owner_id = uuid4()
    other_id = uuid4()
    base = SimpleNamespace(id=uuid4(), knowledge_scope="user_content", owner_account_id=owner_id)
    service = _new_service()
    service.get = lambda *_args, **_kwargs: base

    with pytest.raises(NotFoundException):
        service.get_accessible_base(base.id, SimpleNamespace(id=other_id))


def test_user_should_not_read_disabled_knowledge_base():
    account_id = uuid4()
    base = SimpleNamespace(
        id=uuid4(),
        knowledge_scope="user_content",
        owner_account_id=account_id,
        enabled=False,
    )
    service = _new_service()
    service.get = lambda *_args, **_kwargs: base

    with pytest.raises(NotFoundException):
        service.get_accessible_base(base.id, SimpleNamespace(id=account_id))


def test_user_should_read_own_memory_and_content():
    account_id = uuid4()
    memory_base = SimpleNamespace(id=uuid4(), knowledge_scope="user_memory", owner_account_id=account_id)
    content_base = SimpleNamespace(id=uuid4(), knowledge_scope="user_content", owner_account_id=account_id)
    service = _new_service()

    service.get = lambda _model, base_id: memory_base if base_id == memory_base.id else content_base

    assert service.get_accessible_base(memory_base.id, SimpleNamespace(id=account_id)) is memory_base
    assert service.get_accessible_base(content_base.id, SimpleNamespace(id=account_id)) is content_base


def test_core_models_should_expose_phase1_fields():
    account_id = uuid4()
    admin_user_id = uuid4()
    base = KnowledgeBase(
        name="资料库",
        knowledge_scope="user_content",
        owner_account_id=account_id,
        owner_admin_user_id=admin_user_id,
        operation_context="admin",
        visibility_scope="private",
        target_tenant_id=uuid4(),
        target_project_id=uuid4(),
        created_from="manual_upload",
    )
    memory = UserMemory(
        owner_account_id=account_id,
        memory_type="preference",
        content="用户偏好中文回答",
        confidence=3,
        status="active",
        created_from="conversation_memory",
    )
    source = ExternalDataSource(
        owner_account_id=account_id,
        knowledge_base_id=uuid4(),
        source_type="notion",
        authorization_status="pending",
        sync_status="idle",
    )

    assert base.knowledge_scope == "user_content"
    assert memory.created_from == "conversation_memory"
    assert source.source_type == "notion"


def test_create_base_should_persist_operation_context_in_settings(monkeypatch):
    service = _new_service(_SessionStub([_QueryStub(one_or_none_result=None)]))
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**kwargs),
    )

    service.create_user_content_base(
        name="个人库",
        account=SimpleNamespace(id=uuid4()),
        operation_context="user",
    )

    kwargs = created[0][1]
    assert kwargs["operation_context"] == "user"
    assert kwargs["settings"]["operation_context"] == "user"


class TestResolveKbAndDocumentRefs:
    """知识库/素材引用解析：UUID 与**名称**都接受。

    真实链路实测缺陷：模型把知识库名称「成品库」当 knowledge_base_id 传进视频字幕任务
    → 任务侧按 UUID 查询触发 `invalid input syntax for type uuid: "成品库"`，
    且该错误**中止事务**（后续语句全部 InFailedSqlTransaction），整条任务以不可读方式失败。
    """

    def _service(self, *, bases, documents):
        from internal.service.knowledge_base_service import KnowledgeBaseService

        class _Query:
            def __init__(self, rows):
                self._rows = rows

            def filter(self, *_a, **_k):
                return self

            def filter_by(self, *_a, **_k):
                return self

            def order_by(self, *_a, **_k):
                return self

            def all(self):
                return list(self._rows)

            def first(self):
                return self._rows[0] if self._rows else None

            def one_or_none(self):
                return self._rows[0] if self._rows else None

        class _Session:
            def query(self, model):
                name = getattr(model, "__name__", "")
                return _Query(documents if name == "KnowledgeDocument" else bases)

        service = KnowledgeBaseService.__new__(KnowledgeBaseService)
        service.db = SimpleNamespace(session=_Session())

        def _get(model, _id):
            name = getattr(model, "__name__", "")
            rows = documents if name == "KnowledgeDocument" else bases
            for row in rows:
                if str(getattr(row, "id", "")) == str(_id):
                    return row
            return None

        service.get = _get
        return service

    def test_resolves_by_name_with_render_output_priority(self):
        from internal.entity.knowledge_entity import KnowledgeCreatedFrom

        kb_id = uuid4()
        doc_id = uuid4()
        bases = [
            SimpleNamespace(id=uuid4(), name="成品库", created_from="", knowledge_scope="user_content"),
            SimpleNamespace(
                id=kb_id, name="成品库",
                created_from=KnowledgeCreatedFrom.RENDER_OUTPUT.value,
                knowledge_scope="user_content",
            ),
        ]
        documents = [SimpleNamespace(id=doc_id, name="今天也要加油-8s竖屏", knowledge_base_id=kb_id)]
        service = self._service(bases=bases, documents=documents)

        resolved_kb, resolved_doc = service.resolve_kb_and_document_refs(
            SimpleNamespace(id=uuid4()), "成品库", "今天也要加油-8s竖屏"
        )

        # 同名时优先系统预置成品库（created_from=render_output），不误用用户手建同名库
        assert resolved_kb == kb_id
        assert resolved_doc == doc_id

    def test_resolves_by_uuid(self):
        kb_id = uuid4()
        doc_id = uuid4()
        bases = [SimpleNamespace(id=kb_id, name="素材库", knowledge_scope="user_content")]
        documents = [SimpleNamespace(id=doc_id, name="a.mp4", knowledge_base_id=kb_id)]
        service = self._service(bases=bases, documents=documents)

        resolved_kb, resolved_doc = service.resolve_kb_and_document_refs(
            SimpleNamespace(id=uuid4()), str(kb_id), str(doc_id)
        )

        assert (resolved_kb, resolved_doc) == (kb_id, doc_id)

    def test_unknown_kb_name_raises_readable_error(self):
        service = self._service(bases=[], documents=[])

        with pytest.raises(Exception) as exc:
            service.resolve_kb_and_document_refs(SimpleNamespace(id=uuid4()), "不存在的库", "x")

        assert "找不到知识库" in str(exc.value)

    def test_unknown_document_name_raises_readable_error(self):
        kb_id = uuid4()
        bases = [SimpleNamespace(id=kb_id, name="成品库", knowledge_scope="user_content")]
        service = self._service(bases=bases, documents=[])

        with pytest.raises(Exception) as exc:
            service.resolve_kb_and_document_refs(SimpleNamespace(id=uuid4()), "成品库", "没有的素材")

        assert "找不到素材" in str(exc.value)

    def test_non_uuid_string_is_not_treated_as_uuid(self):
        """核心回归：名称绝不能被当作 UUID 直接进查询（那会中止事务）。"""
        from internal.service.knowledge_base_service import KnowledgeBaseService

        assert KnowledgeBaseService._coerce_uuid("成品库") is None
        assert KnowledgeBaseService._coerce_uuid("") is None
        assert KnowledgeBaseService._coerce_uuid(None) is None
        assert KnowledgeBaseService._coerce_uuid(str(uuid4())) is not None


# ---------------------------------------------------------------------------
# 风格画像库按需创建（2026-10-13 实测：首次使用即 NameError）
#
# 背景：`get_or_create_style_profile_base` 在「库不存在 → 创建」分支里用了
# `logger.info`，而该模块当时**没有模块级 logger** → 首次调用（也是最常见的首次
# 使用路径）直接抛 NameError，整条风格学习链路失败。本组用例锁定该分支可执行。
# ---------------------------------------------------------------------------


def test_get_or_create_style_profile_base_creates_when_missing(monkeypatch):
    from uuid import uuid4

    from internal.entity.knowledge_entity import KnowledgeBaseType
    from internal.service import knowledge_base_service as module

    service = module.KnowledgeBaseService.__new__(module.KnowledgeBaseService)
    created = {}

    class _Query:
        def filter_by(self, **kwargs):
            created["filter"] = kwargs
            return self

        def one_or_none(self):
            return None

    class _Session:
        def query(self, *_a, **_k):
            return _Query()

    service.db = SimpleNamespace(session=_Session())
    account = SimpleNamespace(id=uuid4())

    def _create(model, **kwargs):
        created["kwargs"] = kwargs
        return SimpleNamespace(id=uuid4(), name=kwargs.get("name"))

    monkeypatch.setattr(service, "create", _create, raising=False)

    knowledge_base = service.get_or_create_style_profile_base(account)

    assert knowledge_base is not None
    assert created["kwargs"]["name"] == module.STYLE_PROFILE_BASE_NAME
    assert created["kwargs"]["base_type"] == KnowledgeBaseType.MIXED.value
    assert created["kwargs"]["owner_account_id"] == account.id
def test_get_accessible_base_rejects_system_scope_even_if_owner_matches():
    account_id = uuid4()
    base = SimpleNamespace(
        id=uuid4(),
        knowledge_scope="system",
        owner_account_id=account_id,
        enabled=True,
    )
    service = _new_service()
    service.get = lambda *_args, **_kwargs: base

    with pytest.raises(NotFoundException):
        service.get_accessible_base(base.id, SimpleNamespace(id=account_id))


def test_ensure_document_in_base_rejects_document_from_other_base():
    account = SimpleNamespace(id=uuid4())
    kb_id, other_kb_id, doc_id = uuid4(), uuid4(), uuid4()
    service = _new_service()
    service.get_user_content_base = lambda *_a, **_kw: SimpleNamespace(id=kb_id)
    service.get = lambda *_a, **_kw: SimpleNamespace(
        id=doc_id, knowledge_base_id=other_kb_id
    )

    with pytest.raises(NotFoundException):
        service.ensure_document_in_base(kb_id, doc_id, account)


def test_update_document_normalizes_name_and_clears_partition(monkeypatch):
    from internal.model import KnowledgeDocument

    account = SimpleNamespace(id=uuid4())
    kb = SimpleNamespace(id=uuid4(), partition_mode="none")
    doc = SimpleNamespace(id=uuid4(), name="old", partition_id=uuid4())
    service = _new_service()
    service.ensure_document_in_base = lambda *_a, **_kw: doc
    service.get_user_content_base = lambda *_a, **_kw: kb
    updated = {}
    monkeypatch.setattr(
        service,
        "update",
        lambda instance, **kwargs: updated.update(kwargs) or instance,
    )

    service.update_document(kb.id, doc.id, account, {"name": " 新名字 ", "partition_id": None})

    assert updated == {"name": "新名字", "partition_id": None}


def test_resolve_document_partition_rejects_foreign_or_invalid_partition():
    from internal.exception import ValidateErrorException

    kb = SimpleNamespace(id=uuid4(), partition_mode="none", visibility_scope="private")
    service = _new_service(_SessionStub([_QueryStub(one_or_none_result=None)]))

    with pytest.raises(ValidateErrorException):
        service._resolve_document_partition(kb, "not-a-uuid")

    with pytest.raises(ValidateErrorException):
        service._resolve_document_partition(kb, str(uuid4()))


def test_resolve_document_partition_auto_creates_current_month_partition(monkeypatch):
    from internal.model import KnowledgePartition

    kb = SimpleNamespace(id=uuid4(), partition_mode="date_month", visibility_scope="private")
    service = _new_service(_SessionStub([_QueryStub(one_or_none_result=None)]))
    created = {}
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.update(model=model, kwargs=kwargs)
        or SimpleNamespace(id=uuid4()),
    )

    partition_id = service._resolve_document_partition(kb)

    assert partition_id is not None
    assert created["model"] is KnowledgePartition
    assert len(created["kwargs"]["partition_key"]) == 7  # YYYY-MM
    assert created["kwargs"]["knowledge_base_id"] == kb.id
