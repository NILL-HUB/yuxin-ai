"""知识库标签服务测试：关联读写 + 按标签查素材。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import FailException
from internal.model import KnowledgeBaseTag, KnowledgeDocumentTag
from internal.service.knowledge_tag_service import KnowledgeTagService


class _QueryStub:
    def __init__(self, *, one_or_none=None, all_result=None):
        self._one_or_none = one_or_none
        self._all = [] if all_result is None else all_result

    def filter(self, *_a, **_kw):
        return self

    def filter_by(self, **_kw):
        return self

    def group_by(self, *_a, **_kw):
        return self

    def order_by(self, *_a, **_kw):
        return self

    def one_or_none(self):
        return self._one_or_none

    def all(self):
        return self._all


class _SessionStub:
    def __init__(self, queries):
        self._queries = list(queries)

    def query(self, *_a, **_kw):
        return self._queries.pop(0) if self._queries else _QueryStub()


def _service(queries=None):
    svc = KnowledgeTagService.__new__(KnowledgeTagService)
    svc.db = SimpleNamespace(session=_SessionStub(queries or []))
    return svc


class TestKnowledgeTagService:
    def test_attach_base_tag_creates_link_when_absent(self, monkeypatch):
        svc = _service([_QueryStub(one_or_none=None)])
        created = []
        monkeypatch.setattr(
            svc, "create",
            lambda model, **kw: created.append((model, kw)) or SimpleNamespace(**kw),
        )

        svc.attach_base_tag(uuid4(), uuid4(), uuid4())

        assert created[0][0] is KnowledgeBaseTag
        assert created[0][1]["tag_id"]

    def test_attach_base_tag_is_idempotent(self, monkeypatch):
        existing = SimpleNamespace(id=uuid4())
        svc = _service([_QueryStub(one_or_none=existing)])
        created = []
        monkeypatch.setattr(svc, "create", lambda *a, **kw: created.append(kw))

        result = svc.attach_base_tag(uuid4(), uuid4(), uuid4())

        assert result is existing
        assert created == []

    def test_attach_document_tag_creates_link(self, monkeypatch):
        svc = _service([_QueryStub(one_or_none=None)])
        created = []
        monkeypatch.setattr(
            svc, "create",
            lambda model, **kw: created.append((model, kw)) or SimpleNamespace(**kw),
        )

        svc.attach_document_tag(uuid4(), uuid4(), uuid4())

        assert created[0][0] is KnowledgeDocumentTag

    def test_detach_document_tag_returns_false_when_absent(self):
        svc = _service([_QueryStub(one_or_none=None)])
        assert svc.detach_document_tag(uuid4(), uuid4()) is False

    def test_detach_document_tag_deletes_when_present(self, monkeypatch):
        link = SimpleNamespace(id=uuid4())
        svc = _service([_QueryStub(one_or_none=link)])
        deleted = []
        monkeypatch.setattr(svc, "delete", lambda instance: deleted.append(instance))

        assert svc.detach_document_tag(uuid4(), uuid4()) is True
        assert deleted == [link]

    def test_document_ids_for_tags_returns_intersection_when_match_all(self):
        """match_all=True 时取同时具备全部标签的文档（用分组计数实现交集）。"""
        doc_a, doc_b = uuid4(), uuid4()
        rows = [(doc_a, 2), (doc_b, 1)]
        svc = _service([_QueryStub(all_result=rows)])

        ids = svc.document_ids_for_tags([uuid4(), uuid4()], match_all=True)

        assert ids == [doc_a]

    def test_document_ids_for_tags_returns_union_when_any(self):
        doc_a, doc_b = uuid4(), uuid4()
        rows = [(doc_a, 2), (doc_b, 1)]
        svc = _service([_QueryStub(all_result=rows)])

        ids = svc.document_ids_for_tags([uuid4()], match_all=False)

        assert set(ids) == {doc_a, doc_b}

    def test_document_ids_for_tags_returns_empty_for_blank_input(self):
        svc = _service([])
        assert svc.document_ids_for_tags([], match_all=False) == []
        assert svc.document_ids_for_tags([], match_all=True) == []

    def test_list_document_tags_returns_tag_rows(self):
        tag = SimpleNamespace(id=uuid4(), name="产品A")
        svc = _service([_QueryStub(all_result=[SimpleNamespace(tag_id=uuid4())]),
                        _QueryStub(all_result=[tag])])
        assert svc.list_document_tags(uuid4()) == [tag]

    def test_list_document_tags_returns_empty_without_links(self):
        svc = _service([_QueryStub(all_result=[])])
        assert svc.list_document_tags(uuid4()) == []

    def test_attach_document_tag_rejects_when_document_not_found(self):
        """给不存在的素材打标签应报错，避免产生悬挂关联。"""
        svc = _service([_QueryStub(one_or_none=None)])
        with pytest.raises(FailException):
            svc.attach_document_tag(uuid4(), uuid4(), uuid4(), verify_document=True)

    def test_attach_document_tag_proceeds_when_document_exists(self, monkeypatch):
        doc = SimpleNamespace(id=uuid4())
        svc = _service([_QueryStub(one_or_none=doc), _QueryStub(one_or_none=None)])
        created = []
        monkeypatch.setattr(
            svc, "create",
            lambda model, **kw: created.append((model, kw)) or SimpleNamespace(**kw),
        )

        svc.attach_document_tag(uuid4(), doc.id, uuid4(), verify_document=True)

        assert created[0][0] is KnowledgeDocumentTag

    def test_resolve_tag_ids_by_names_returns_matching_ids(self):
        tag = SimpleNamespace(id=uuid4(), name="产品A")
        svc = _service([_QueryStub(all_result=[tag])])

        assert svc.resolve_tag_ids_by_names(["产品A"]) == [tag.id]

    def test_resolve_tag_ids_by_names_returns_empty_for_blank_input(self):
        svc = _service([])
        assert svc.resolve_tag_ids_by_names([]) == []
        assert svc.resolve_tag_ids_by_names(["", "  "]) == []

    def test_resolve_tag_ids_by_names_returns_empty_when_no_match(self):
        svc = _service([_QueryStub(all_result=[])])
        assert svc.resolve_tag_ids_by_names(["不存在"]) == []
class TestAccountTags:
    def test_create_account_tag_rejects_blank_and_too_long(self):
        svc = _service([])
        with pytest.raises(FailException):
            svc.create_account_tag(uuid4(), "   ")
        with pytest.raises(FailException):
            svc.create_account_tag(uuid4(), "x" * 51)

    def test_create_account_tag_is_idempotent_for_same_name(self):
        existing = SimpleNamespace(id=uuid4(), name="产品A")
        svc = _service([_QueryStub(one_or_none=existing)])
        created = []
        svc.create = lambda *a, **kw: created.append(kw)

        result = svc.create_account_tag(uuid4(), " 产品A ")

        assert result is existing
        assert created == []

    def test_create_account_tag_creates_custom_active_tag(self):
        from internal.model import Tag

        account_id = uuid4()
        svc = _service([_QueryStub(one_or_none=None)])
        created = []
        svc.create = lambda model, **kw: created.append((model, kw)) or SimpleNamespace(**kw)

        result = svc.create_account_tag(account_id, " 产品A ")

        assert created[0][0] is Tag
        assert created[0][1]["account_id"] == account_id
        assert created[0][1]["name"] == "产品A"
        assert created[0][1]["tag_type"] == "custom"
        assert created[0][1]["status"] == "active"
        assert result.name == "产品A"

    def test_list_account_tags_returns_active_tags_of_account(self):
        tag = SimpleNamespace(id=uuid4(), name="产品A")
        svc = _service([_QueryStub(all_result=[tag])])

        assert svc.list_account_tags(uuid4()) == [tag]


class TestBaseTagsAndOwnedTag:
    def test_get_owned_active_tag_returns_none_when_absent(self):
        svc = _service([_QueryStub(one_or_none=None)])
        assert svc.get_owned_active_tag(uuid4(), uuid4()) is None

    def test_get_owned_active_tag_returns_tag(self):
        tag = SimpleNamespace(id=uuid4(), name="产品A")
        svc = _service([_QueryStub(one_or_none=tag)])
        assert svc.get_owned_active_tag(uuid4(), tag.id) is tag

    def test_list_base_tags_returns_tags(self):
        tag = SimpleNamespace(id=uuid4(), name="重点库")
        svc = _service([
            _QueryStub(all_result=[SimpleNamespace(tag_id=tag.id)]),
            _QueryStub(all_result=[tag]),
        ])
        assert svc.list_base_tags(uuid4()) == [tag]

    def test_list_base_tags_returns_empty_without_links(self):
        svc = _service([_QueryStub(all_result=[])])
        assert svc.list_base_tags(uuid4()) == []

    def test_detach_base_tag_deletes_link(self, monkeypatch):
        link = SimpleNamespace(id=uuid4())
        svc = _service([_QueryStub(one_or_none=link)])
        deleted = []
        monkeypatch.setattr(svc, "delete", lambda instance: deleted.append(instance))

        assert svc.detach_base_tag(uuid4(), uuid4()) is True
        assert deleted == [link]

    def test_detach_base_tag_returns_false_when_absent(self):
        svc = _service([_QueryStub(one_or_none=None)])
        assert svc.detach_base_tag(uuid4(), uuid4()) is False


class TestSuggestDocumentTags:
    def _service(self, *, doc, segments, tags):
        svc = KnowledgeTagService.__new__(KnowledgeTagService)

        class _Q:
            def filter_by(self, **_kw):
                return self

            def filter(self, *_a, **_kw):
                return self

            def order_by(self, *_a, **_kw):
                return self

            def limit(self, *_a, **_kw):
                return self

            def one_or_none(self):
                return doc

            def all(self):
                return segments

        svc.db = SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_kw: _Q()))
        svc.list_account_tags = lambda _account_id: list(tags)
        return svc

    def test_suggest_returns_matched_candidate_tags_only(self, monkeypatch):
        tag_a = SimpleNamespace(id=uuid4(), name="产品A")
        tag_b = SimpleNamespace(id=uuid4(), name="教程")
        doc = SimpleNamespace(id=uuid4(), name="新品卖点视频.mp4")
        segments = [SimpleNamespace(content="介绍产品A的三大卖点")]
        svc = self._service(doc=doc, segments=segments, tags=[tag_a, tag_b])
        captured = {}

        class _Model:
            def invoke(self, prompt):
                captured["prompt"] = prompt
                return SimpleNamespace(content='["产品a", "不存在的标签", "教程", "产品A"]')

        monkeypatch.setattr(
            "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
            staticmethod(lambda key, **kw: captured.update(kw) and "PROMPT" or "PROMPT"),
        )
        monkeypatch.setattr(
            "internal.service.language_model_service.LanguageModelService.get_feature_model",
            staticmethod(lambda _key: _Model()),
        )

        result = svc.suggest_document_tags(doc.id, uuid4())

        assert [tag.name for tag in result] == ["产品A", "教程"]
        assert captured["name"] == "新品卖点视频.mp4"
        assert "产品A" in captured["tags"]

    def test_suggest_returns_empty_when_no_candidate_tags(self):
        svc = self._service(doc=SimpleNamespace(id=uuid4(), name="x"), segments=[], tags=[])
        assert svc.suggest_document_tags(uuid4(), uuid4()) == []

    def test_suggest_raises_readable_error_when_model_fails(self, monkeypatch):
        tag = SimpleNamespace(id=uuid4(), name="产品A")
        svc = self._service(
            doc=SimpleNamespace(id=uuid4(), name="x"),
            segments=[SimpleNamespace(content="内容")],
            tags=[tag],
        )
        monkeypatch.setattr(
            "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
            staticmethod(lambda key, **kw: "PROMPT"),
        )

        def _boom(_key):
            raise RuntimeError("model down")

        monkeypatch.setattr(
            "internal.service.language_model_service.LanguageModelService.get_feature_model",
            staticmethod(_boom),
        )
        with pytest.raises(FailException, match="自动打标暂不可用"):
            svc.suggest_document_tags(uuid4(), uuid4())

    def test_parse_tag_suggestions_handles_json_and_delimiters(self):
        assert KnowledgeTagService._parse_tag_suggestions('```json\n["A", "B"]\n```') == ["A", "B"]
        assert KnowledgeTagService._parse_tag_suggestions("A，B\nC") == ["A", "B", "C"]
