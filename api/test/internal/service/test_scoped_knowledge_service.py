from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ForbiddenException, ValidateErrorException
from internal.model import KnowledgeBase
from internal.service.scoped_knowledge_service import (
    SystemKnowledgeService,
    UserContentKnowledgeService,
)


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


def test_system_knowledge_service_should_require_admin_context(monkeypatch):
    admin_user_id = uuid4()
    embedding_model_id = uuid4()
    service = SystemKnowledgeService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=None)])),
        retrieval_service=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**kwargs),
    )
    monkeypatch.setattr(
        service,
        "auto_select_embedding_model",
        lambda: SimpleNamespace(id=embedding_model_id),
    )
    updated = []
    monkeypatch.setattr(
        service,
        "update",
        lambda kb, **kwargs: updated.append(kwargs) or kb,
    )

    result = service.create_system_knowledge(
        name="平台规则",
        admin_user=SimpleNamespace(id=admin_user_id),
        description="平台统一规则",
    )

    assert created[0][0] is KnowledgeBase
    assert result.knowledge_scope == "system"
    assert result.owner_account_id is None
    assert result.owner_admin_user_id == admin_user_id
    assert result.operation_context == "admin"
    assert updated == [{"embedding_model_id": embedding_model_id}]

    with pytest.raises(ForbiddenException):
        service.create_system_knowledge(name="非法系统知识", admin_user=None)


def test_user_content_service_should_create_home_upload_as_user_content(monkeypatch):
    account_id = uuid4()
    admin_user_id = uuid4()
    service = UserContentKnowledgeService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=None)])),
        retrieval_service=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )
    monkeypatch.setattr(service, "create", lambda _model, **kwargs: SimpleNamespace(**kwargs))

    result = service.create_home_upload_base(
        name="管理员个人上传",
        account=SimpleNamespace(id=account_id),
        admin_user=SimpleNamespace(id=admin_user_id, account_id=account_id),
    )

    assert result.knowledge_scope == "user_content"
    assert result.owner_account_id == account_id
    assert result.owner_admin_user_id is None
    assert result.operation_context == "user"
    assert result.created_from == "manual_upload"


def test_user_content_service_should_list_authorized_system_and_current_user_bases():
    account_id = uuid4()
    other_account_id = uuid4()
    system_base = SimpleNamespace(
        id=uuid4(), name="系统", knowledge_scope="system", owner_account_id=None, enabled=True
    )
    own_base = SimpleNamespace(
        id=uuid4(), name="我的资料", knowledge_scope="user_content", owner_account_id=account_id, enabled=True
    )
    other_base = SimpleNamespace(
        id=uuid4(), name="别人资料", knowledge_scope="user_content", owner_account_id=other_account_id, enabled=True
    )
    service = UserContentKnowledgeService(
        db=_fake_db(_SessionStub([_QueryStub(all_result=[system_base, own_base, other_base])])),
        retrieval_service=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )

    result = service.list_authorized_bases(SimpleNamespace(id=account_id))

    assert [base.name for base in result] == ["系统", "我的资料"]


def _system_service_with_kb(kb):
    service = SystemKnowledgeService(
        db=_fake_db(_SessionStub()),
        retrieval_service=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )
    service.get_system_knowledge = lambda _kb_id: kb
    return service


def test_admin_upload_document_rejects_empty_file():
    from io import BytesIO
    from werkzeug.datastructures import FileStorage

    kb = SimpleNamespace(id=uuid4(), base_type="mixed")
    service = _system_service_with_kb(kb)
    called = []
    service._get_cos_service = lambda: SimpleNamespace(
        upload_file=lambda **kw: called.append(kw)
    )

    with pytest.raises(ValidateErrorException):
        service.upload_document_for_admin(
            kb.id, FileStorage(stream=BytesIO(b""), filename="empty.md")
        )

    assert called == []


def test_admin_upload_document_rejects_disallowed_extension():
    from io import BytesIO
    from werkzeug.datastructures import FileStorage

    kb = SimpleNamespace(id=uuid4(), base_type="mixed")
    service = _system_service_with_kb(kb)
    called = []
    service._get_cos_service = lambda: SimpleNamespace(
        upload_file=lambda **kw: called.append(kw)
    )

    with pytest.raises(ValidateErrorException):
        service.upload_document_for_admin(
            kb.id, FileStorage(stream=BytesIO(b"data"), filename="tool.exe")
        )

    assert called == []


def test_admin_upload_document_uses_platform_upload_without_account(monkeypatch):
    from io import BytesIO
    from werkzeug.datastructures import FileStorage
    from internal.model import KnowledgeDocument

    kb = SimpleNamespace(id=uuid4(), base_type="mixed")
    service = _system_service_with_kb(kb)
    captured = {}
    upload_file = SimpleNamespace(id=uuid4(), name="rule.md")

    service._get_cos_service = lambda: SimpleNamespace(
        upload_file=lambda **kw: captured.update(kw) or upload_file
    )
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs))
        or SimpleNamespace(id=uuid4(), knowledge_base_id=kb.id),
    )
    dispatched = []
    monkeypatch.setattr(
        service, "_dispatch_document_indexing", lambda doc_id: dispatched.append(doc_id)
    )

    document = service.upload_document_for_admin(
        kb.id, FileStorage(stream=BytesIO(b"# rule"), filename="rule.md")
    )

    assert captured["account"] is None
    assert captured["only_image"] is False
    assert created[0][0] is KnowledgeDocument
    assert created[0][1]["owner_account_id"] is None
    assert dispatched == [document.id]


def test_admin_text_document_rejects_blank_content():
    kb = SimpleNamespace(id=uuid4(), base_type="mixed")
    service = _system_service_with_kb(kb)

    with pytest.raises(ValidateErrorException):
        service.create_text_document_for_admin(kb.id, name="规则", content="   ")
    with pytest.raises(ValidateErrorException):
        service.create_text_document_for_admin(kb.id, name=" ", content="内容")
