"""知识库域 P1/P2 修复回归：名称校验、片段启停/编辑契约、空文件、命中分数。

覆盖的缺陷：
1. 创建/更新知识库不校验名称长度（300 字符直进 varchar(255) 报 500）；
2. 更新允许空名称；
3. 片段启停/编辑因路由与服务字段名不一致（is_enabled vs enabled）必 500，
   且 content 缺省被补成 "" 会清空内容；
4. 0 字节文件被当作上传成功（completed / character_count=0）；
5. 全文检索命中 score 恒为 0，前端显示「命中但 0 分」。
"""

import io
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from werkzeug.datastructures import FileStorage

from internal.exception import ValidateErrorException
from internal.model.knowledge import KNOWLEDGE_BASE_NAME_MAX_LENGTH
from internal.service.knowledge_base_service import (
    FULL_TEXT_HIT_BASE_SCORE,
    KnowledgeBaseService,
)


class _QueryStub:
    def __init__(self, *, one_or_none_result=None):
        self._one_or_none = one_or_none_result

    def filter(self, *_args, **_kwargs):
        return self

    def filter_by(self, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none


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


def _new_service(session=None):
    return KnowledgeBaseService(
        db=SimpleNamespace(session=session or _SessionStub(), auto_commit=lambda: _auto_commit()),
        retrieval_service=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )


def _create(service, name):
    return service.create_user_content_base(name=name, account=SimpleNamespace(id=uuid4()))


# ==================== 1/2. 名称校验（创建与更新同一入口） ====================

def test_create_base_rejects_name_over_db_column_width():
    """300 字符名称必须在服务层拒绝（DB 列宽 255），不得落到 DB 截断报错。"""
    service = _new_service()
    with pytest.raises(ValidateErrorException) as exc:
        _create(service, "库" * 300)
    assert str(KNOWLEDGE_BASE_NAME_MAX_LENGTH) in exc.value.message


def test_create_base_accepts_name_at_column_width(monkeypatch):
    """边界值 255 字符必须放行（否则用户永远建不出合法长名）。"""
    service = _new_service(_SessionStub([_QueryStub()]))
    monkeypatch.setattr(service, "create", lambda model, **kwargs: SimpleNamespace(**kwargs))

    result = _create(service, "库" * KNOWLEDGE_BASE_NAME_MAX_LENGTH)

    assert result.name == "库" * KNOWLEDGE_BASE_NAME_MAX_LENGTH


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_create_base_rejects_blank_name(name):
    service = _new_service()
    with pytest.raises(ValidateErrorException):
        _create(service, name)


def test_create_base_rejects_control_characters():
    service = _new_service()
    with pytest.raises(ValidateErrorException):
        _create(service, "非法\u0000名称")


def test_create_base_trims_name_before_persisting(monkeypatch):
    """校验 trim 与落库必须同口径：不能校验 trim 后的值、落库写原文。"""
    service = _new_service(_SessionStub([_QueryStub()]))
    monkeypatch.setattr(service, "create", lambda model, **kwargs: SimpleNamespace(**kwargs))

    result = _create(service, "  素材库  ")

    assert result.name == "素材库"


def _update_service(monkeypatch):
    service = _new_service(_SessionStub([_QueryStub(one_or_none_result=None)]))
    knowledge_base = SimpleNamespace(id=uuid4(), settings={})
    monkeypatch.setattr(service, "get_user_content_base", lambda *_a: knowledge_base)
    captured = {}
    monkeypatch.setattr(
        service, "update", lambda instance, **kwargs: captured.update(kwargs) or instance
    )
    return service, knowledge_base, captured


def _update_req(name: str, description: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        name=SimpleNamespace(data=name),
        description=SimpleNamespace(data=description),
        icon=SimpleNamespace(data=""),
    )


def test_update_base_rejects_blank_name(monkeypatch):
    service, knowledge_base, _captured = _update_service(monkeypatch)
    with pytest.raises(ValidateErrorException):
        service.update_user_content_base(
            knowledge_base.id, _update_req("  "), SimpleNamespace(id=uuid4())
        )


def test_update_base_rejects_name_over_limit(monkeypatch):
    service, knowledge_base, _captured = _update_service(monkeypatch)
    with pytest.raises(ValidateErrorException):
        service.update_user_content_base(
            knowledge_base.id, _update_req("库" * 300), SimpleNamespace(id=uuid4())
        )


def test_update_base_persists_trimmed_valid_name(monkeypatch):
    service, knowledge_base, captured = _update_service(monkeypatch)
    service.update_user_content_base(
        knowledge_base.id, _update_req("  新名字  ", "说明"), SimpleNamespace(id=uuid4())
    )
    assert captured["name"] == "新名字"


# ==================== 3. 片段启停 / 编辑契约 ====================

def _segment_service():
    service = _new_service()
    kb_id, doc_id, seg_id = uuid4(), uuid4(), uuid4()
    segment = SimpleNamespace(
        id=seg_id, knowledge_base_id=kb_id, knowledge_document_id=doc_id, content="原文"
    )
    service.get_user_content_base = lambda *_a: SimpleNamespace(id=kb_id)
    service.get = lambda model, _id: segment
    captured = {}
    service.update = lambda instance, **kwargs: captured.update(kwargs) or instance
    indexed = []
    service._get_knowledge_vector_service = lambda: SimpleNamespace(
        index_segment=lambda seg, kb: indexed.append(seg.id)
    )
    service.get = lambda model, ident: (
        segment if ident == seg_id else SimpleNamespace(id=kb_id)
    )
    return service, kb_id, doc_id, seg_id, captured, indexed


def test_update_segment_toggle_does_not_touch_content():
    """只切启停时，未提供的 content 必须是 None —— 历史 bug 会把它清成 ""。"""
    service, kb_id, doc_id, seg_id, captured, indexed = _segment_service()
    req = SimpleNamespace(enabled=SimpleNamespace(data=False))

    service.update_segment(kb_id, doc_id, seg_id, req, SimpleNamespace(id=uuid4()))

    assert captured == {"enabled": False}
    assert indexed == []


def test_update_segment_content_only_keeps_enabled_state():
    service, kb_id, doc_id, seg_id, captured, indexed = _segment_service()
    req = SimpleNamespace(content=SimpleNamespace(data="改过的内容"))

    service.update_segment(kb_id, doc_id, seg_id, req, SimpleNamespace(id=uuid4()))

    assert captured["content"] == "改过的内容"
    assert captured["character_count"] == len("改过的内容")
    assert "enabled" not in captured
    assert indexed == [seg_id]


def test_update_segment_rejects_blank_content():
    service, kb_id, doc_id, seg_id, _captured, _indexed = _segment_service()
    req = SimpleNamespace(content=SimpleNamespace(data="   "))

    with pytest.raises(ValidateErrorException):
        service.update_segment(kb_id, doc_id, seg_id, req, SimpleNamespace(id=uuid4()))


def test_update_segment_rejects_non_bool_enabled():
    service, kb_id, doc_id, seg_id, _captured, _indexed = _segment_service()
    req = SimpleNamespace(enabled=SimpleNamespace(data="false"))

    with pytest.raises(ValidateErrorException):
        service.update_segment(kb_id, doc_id, seg_id, req, SimpleNamespace(id=uuid4()))


# ==================== 4. 空文件上传 ====================

def test_upload_document_rejects_empty_file_before_storage(monkeypatch):
    """0 字节文件必须在上传存储前拒绝：不建 UploadFile、不建文档、不扣配额。"""
    service = _new_service()
    service.get_accessible_base = lambda *_a: SimpleNamespace(
        id=uuid4(), base_type="mixed", storage_location="cloud"
    )
    service._assert_not_render_output_base = lambda *_a: None
    service._assert_media_type_allowed = lambda *_a: None
    storage_calls = []
    service._get_cos_service = lambda: SimpleNamespace(
        upload_file=lambda **kwargs: storage_calls.append(kwargs)
    )

    empty = FileStorage(stream=io.BytesIO(b""), filename="空.txt")
    with pytest.raises(ValidateErrorException):
        service.upload_document(uuid4(), empty, SimpleNamespace(id=uuid4()))

    assert storage_calls == []


def test_create_document_from_upload_file_rejects_zero_size_record():
    """分片/工具/媒体抓取建档入口同样拒绝 0 字节记录。"""
    service = _new_service()
    service.get_accessible_base = lambda *_a: SimpleNamespace(id=uuid4(), base_type="mixed")
    service._assert_not_render_output_base = lambda *_a: None
    service._assert_media_type_allowed = lambda *_a: None
    service._get_knowledge_indexing_service = lambda: SimpleNamespace(
        build_document=lambda *_a: pytest.fail("空文件不得触发索引")
    )
    created = []
    service.create = lambda model, **kwargs: created.append(kwargs)

    with pytest.raises(ValidateErrorException):
        service.create_document_from_upload_file(
            knowledge_base_id=uuid4(),
            upload_file=SimpleNamespace(id=uuid4(), name="空.txt", extension="txt", size=0),
            account=SimpleNamespace(id=uuid4()),
        )

    assert created == []


def test_import_local_documents_rejects_zero_byte_file(monkeypatch):
    """本机导入同一口径：0 字节文件不得登记为文档（否则留下永远为空的素材）。"""
    from internal.service import local_kb_storage_service as local_kb_service

    service = _new_service()
    knowledge_base = SimpleNamespace(
        id=uuid4(), storage_location="local", local_device_id="dev-1", local_root=""
    )
    service.get_accessible_base = lambda *_a, **_k: knowledge_base
    service._assert_not_render_output_base = lambda *_a, **_k: None
    service._assert_media_type_allowed = lambda *_a, **_k: None
    created = []
    service.create = lambda model, **kwargs: created.append(kwargs) or SimpleNamespace(
        id=uuid4(), name=kwargs.get("name")
    )
    monkeypatch.setattr(
        local_kb_service,
        "stat_local_kb_file",
        lambda **kwargs: {"ok": True, "exists": True, "size": 0, "is_dir": False},
    )

    with pytest.raises(ValidateErrorException):
        service.import_local_documents(
            knowledge_base.id,
            SimpleNamespace(id=uuid4()),
            paths=["D:/kb-root/empty.txt"],
            device_id="dev-1",
        )

    assert created == []


# ==================== 5. 全文检索命中分数 ====================

def test_resolve_hit_score_gives_base_score_for_full_text_hit():
    hit = SimpleNamespace(metadata={"segment_id": "s1", "retrieval": "full_text", "score": 0})
    assert KnowledgeBaseService.resolve_hit_score(hit) == FULL_TEXT_HIT_BASE_SCORE


def test_resolve_hit_score_keeps_semantic_score():
    hit = SimpleNamespace(metadata={"segment_id": "s1", "retrieval": "semantic", "score": 0.83})
    assert KnowledgeBaseService.resolve_hit_score(hit) == pytest.approx(0.83)


def test_resolve_hit_score_tolerates_broken_metadata():
    assert KnowledgeBaseService.resolve_hit_score(
        SimpleNamespace(metadata={"retrieval": "semantic", "score": "bad"})
    ) == 0.0
    assert KnowledgeBaseService.resolve_hit_score(SimpleNamespace(metadata=None)) == 0.0
