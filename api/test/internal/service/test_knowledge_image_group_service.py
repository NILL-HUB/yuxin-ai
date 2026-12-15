"""知识库图片组服务测试：创建/加入/移除/非图片拒绝/封面联动。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.entity.knowledge_entity import DocumentMediaType
from internal.exception import NotFoundException, ValidateErrorException
from internal.model import KnowledgeDocument, KnowledgeImageGroup, KnowledgeImageGroupItem
from internal.service.knowledge_image_group_service import KnowledgeImageGroupService


class _Query:
    def __init__(self, *, one=None, all_result=None, scalar=None):
        self.one = one
        self.all_result = [] if all_result is None else all_result
        self.scalar_result = scalar

    def filter(self, *_a, **_k):
        return self

    def filter_by(self, *_a, **_k):
        return self

    def order_by(self, *_a, **_k):
        return self

    def group_by(self, *_a, **_k):
        return self

    def one_or_none(self):
        return self.one

    def all(self):
        return self.all_result

    def scalar(self):
        return self.scalar_result


class _Session:
    def __init__(self, queries):
        self._queries = list(queries)

    def query(self, *_a, **_k):
        return self._queries.pop(0) if self._queries else _Query()


def _service(queries):
    svc = KnowledgeImageGroupService.__new__(KnowledgeImageGroupService)
    svc.db = SimpleNamespace(session=_Session(queries))
    return svc


def test_create_group_rejects_duplicate_name():
    svc = _service([_Query(one=SimpleNamespace(id=uuid4()))])
    with pytest.raises(ValidateErrorException, match="同名"):
        svc.create_group(uuid4(), uuid4(), "产品图")


def test_add_item_rejects_non_image_document():
    group = SimpleNamespace(id=uuid4(), knowledge_base_id=uuid4(), account_id=uuid4())
    doc = SimpleNamespace(
        id=uuid4(), knowledge_base_id=group.knowledge_base_id, media_type="document"
    )
    svc = _service([_Query(one=group), _Query(one=doc)])
    with pytest.raises(ValidateErrorException, match="图片素材"):
        svc.add_item(group.knowledge_base_id, group.id, group.account_id, doc.id)


def test_add_item_creates_link_for_image_and_appends_order(monkeypatch):
    kb_id, account_id = uuid4(), uuid4()
    group = SimpleNamespace(
        id=uuid4(), knowledge_base_id=kb_id, account_id=account_id, cover_document_id=None
    )
    doc = SimpleNamespace(
        id=uuid4(),
        knowledge_base_id=kb_id,
        owner_account_id=account_id,
        media_type=DocumentMediaType.IMAGE.value,
    )
    svc = _service([
        _Query(one=group),
        _Query(one=doc),
        _Query(one=None),
        _Query(scalar=2),
    ])
    created = []
    monkeypatch.setattr(
        svc,
        "create",
        lambda model, **kw: created.append((model, kw)) or SimpleNamespace(**kw),
    )

    result = svc.add_item(kb_id, group.id, account_id, doc.id, caption="主图")

    assert result.sort_order == 3
    assert created[0][0] is KnowledgeImageGroupItem
    assert created[0][1]["caption"] == "主图"


def test_remove_item_clears_cover_when_removing_cover(monkeypatch):
    kb_id, account_id, doc_id = uuid4(), uuid4(), uuid4()
    group = SimpleNamespace(
        id=uuid4(),
        knowledge_base_id=kb_id,
        account_id=account_id,
        cover_document_id=doc_id,
    )
    link = SimpleNamespace(id=uuid4())
    svc = _service([_Query(one=group), _Query(one=link)])
    deleted, updated = [], []
    monkeypatch.setattr(svc, "delete", lambda instance: deleted.append(instance))
    monkeypatch.setattr(svc, "update", lambda instance, **kw: updated.append(kw))

    assert svc.remove_item(kb_id, group.id, account_id, doc_id) is True
    assert deleted == [link]
    assert updated == [{"cover_document_id": None}]


def test_get_group_not_found_raises():
    svc = _service([_Query(one=None)])
    with pytest.raises(NotFoundException, match="图片组不存在"):
        svc.get_group(uuid4(), uuid4(), uuid4())
