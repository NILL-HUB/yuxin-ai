from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.documents import Document as LCDocument

from internal.entity.dataset_entity import DocumentStatus, SegmentStatus
from internal.model import KnowledgeDocument, KnowledgeSegment, UploadFile
from internal.service.knowledge_indexing_service import KnowledgeIndexingService


@contextmanager
def _auto_commit():
    yield


class _ScalarQuery:
    def __init__(self, value=0):
        self._value = value

    def filter(self, *_args, **_kwargs):
        return self

    def scalar(self):
        return self._value


class _OneOrNoneQuery:
    def __init__(self, result=None):
        self._result = result

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._result


class _UpdateQuery:
    def __init__(self):
        self.payloads = []

    def filter(self, *_args, **_kwargs):
        return self

    def update(self, payload):
        self.payloads.append(payload)
        return 1


class _Session:
    def __init__(self, upload_file=None, segment=None):
        self._upload_file = upload_file
        self._segment = segment
        self._scalar_value = 0
        self._update_query = _UpdateQuery()

    def query(self, model):
        if model is UploadFile:
            return _OneOrNoneQuery(self._upload_file)
        if model is KnowledgeSegment:
            return self._update_query
        return _OneOrNoneQuery()

    @property
    def update_query(self):
        return self._update_query


class _Db:
    def __init__(self, session):
        self.session = session

    def auto_commit(self):
        return _auto_commit()


def _build_service(db=None, file_extractor=None,
                   embeddings_service=None, jieba_service=None,
                   knowledge_vector_service=None, media_extractor=None):
    return KnowledgeIndexingService(
        db=db or SimpleNamespace(session=SimpleNamespace()),
        file_extractor=file_extractor or SimpleNamespace(),
        embeddings_service=embeddings_service or SimpleNamespace(calculate_token_count=lambda _t: 1),
        jieba_service=jieba_service or SimpleNamespace(extract_keywords=lambda _t, _k: ["kw"]),
        knowledge_vector_service=knowledge_vector_service or SimpleNamespace(
            index_segment=lambda _seg, _kb: str(_seg.id)
        ),
        media_extractor=media_extractor or SimpleNamespace(
            extract=lambda _doc, _file: []
        ),
    )


def _make_document(doc_id=None, upload_file_id=None):
    return SimpleNamespace(
        id=doc_id or uuid4(),
        knowledge_base_id=uuid4(),
        owner_account_id=uuid4(),
        name="demo.txt",
        upload_file_id=upload_file_id or uuid4(),
        character_count=0,
        token_count=0,
        status=DocumentStatus.WAITING.value,
        error="",
        knowledge_base=SimpleNamespace(
            id=uuid4(),
            knowledge_scope="user_content",
            owner_account_id=uuid4(),
        ),
    )


class TestKnowledgeIndexingService:
    def test_build_document_should_run_full_pipeline_and_mark_completed(self, monkeypatch):
        document = _make_document()
        service = _build_service()
        monkeypatch.setattr(service, "get", lambda _model, _pk: document)

        pipeline = []

        def _fake_update(target, **kwargs):
            pipeline.append((target, kwargs))

        monkeypatch.setattr(service, "update", _fake_update)
        monkeypatch.setattr(
            service,
            "_parsing",
            lambda doc: pipeline.append(("parsing", doc.id)) or [LCDocument(page_content="text")],
        )
        monkeypatch.setattr(
            service,
            "_splitting",
            lambda doc, lc_docs: pipeline.append(("splitting", doc.id, len(lc_docs))) or [
                LCDocument(page_content="seg", metadata={"segment_id": "seg-1"}),
            ],
        )
        monkeypatch.setattr(
            service,
            "_indexing",
            lambda doc, lc_segs: pipeline.append(("indexing", doc.id, len(lc_segs))),
        )
        monkeypatch.setattr(
            service,
            "_completed",
            lambda doc, lc_segs: pipeline.append(("completed", doc.id, len(lc_segs))) or _fake_update(
                doc, status=DocumentStatus.COMPLETED.value
            ),
        )

        service.build_document(document.id, SimpleNamespace(id=uuid4()))

        steps = [item[0] for item in pipeline if isinstance(item[0], str)]
        assert steps == ["parsing", "splitting", "indexing", "completed"]
        update_calls = [
            item for item in pipeline
            if len(item) == 2 and isinstance(item[0], SimpleNamespace) and isinstance(item[1], dict)
        ]
        status_updates = [kwargs.get("status") for _, kwargs in update_calls]
        assert DocumentStatus.PARSING.value in status_updates
        assert any(
            target is document and kwargs.get("status") == DocumentStatus.COMPLETED.value
            for target, kwargs in update_calls
        )

    def test_build_document_should_mark_error_when_pipeline_fails(self, monkeypatch):
        document = _make_document()
        service = _build_service()
        monkeypatch.setattr(service, "get", lambda _model, _pk: document)

        updates = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: updates.append((target, kwargs)))
        monkeypatch.setattr(
            service,
            "_parsing",
            lambda _doc: (_ for _ in ()).throw(RuntimeError("parse-boom")),
        )
        reports = []
        monkeypatch.setattr(
            "internal.service.proactive_event_service.ProactiveEventService.report_document_index_failed",
            lambda self, **kwargs: reports.append(kwargs),
        )

        service.build_document(document.id, SimpleNamespace(id=uuid4()))

        error_update = next(
            (kwargs for target, kwargs in updates
             if target is document and kwargs.get("status") == DocumentStatus.ERROR.value),
            None,
        )
        assert error_update is not None
        assert "parse-boom" in error_update.get("error", "")
        # 失败必须上报主动动态（否则用户以为素材已入库，实际检索不到）
        assert reports and reports[0]["document_id"] == document.id
        assert reports[0]["document_name"] == "demo.txt"
        assert "parse-boom" in reports[0]["error"]

    def test_build_documents_should_continue_when_single_document_fails(self, monkeypatch):
        doc_ok = _make_document()
        doc_error = _make_document()
        service = _build_service()

        get_map = {doc_ok.id: doc_ok, doc_error.id: doc_error}
        monkeypatch.setattr(service, "get", lambda _model, pk: get_map.get(pk))

        steps_by_doc = {doc_ok.id: [], doc_error.id: []}

        def _fake_parsing(document):
            steps_by_doc[document.id].append("parsing")
            if document is doc_error:
                raise RuntimeError("single-fail")
            return [LCDocument(page_content="text")]

        monkeypatch.setattr(service, "_parsing", _fake_parsing)
        monkeypatch.setattr(
            service,
            "_splitting",
            lambda doc, _lc_docs: steps_by_doc[doc.id].append("splitting") or [
                LCDocument(page_content="seg", metadata={"segment_id": "s1"}),
            ],
        )
        monkeypatch.setattr(
            service,
            "_indexing",
            lambda doc, _segs: steps_by_doc[doc.id].append("indexing"),
        )
        monkeypatch.setattr(
            service,
            "_completed",
            lambda doc, _segs: steps_by_doc[doc.id].append("completed"),
        )

        error_updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: error_updates.append((target, kwargs)) if kwargs.get("status") == DocumentStatus.ERROR.value else None,
        )

        service.build_documents([doc_ok.id, doc_error.id], SimpleNamespace(id=uuid4()))

        assert steps_by_doc[doc_ok.id] == ["parsing", "splitting", "indexing", "completed"]
        assert steps_by_doc[doc_error.id] == ["parsing"]
        assert any(target is doc_error for target, _ in error_updates)

    def test_clean_extra_text_should_remove_control_characters(self):
        service = _build_service()

        result = service._clean_extra_text("hello\x00<|world|>\uFFFE")

        assert "\x00" not in result
        assert "<world>" in result
        assert "\uFFFE" not in result

    def test_completed_should_update_segments_and_document(self, monkeypatch):
        document = _make_document()
        session = _Session()
        db = _Db(session)
        service = _build_service(db=db)

        updates = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: updates.append((target, kwargs)))

        lc_segments = [
            LCDocument(page_content="seg-1", metadata={"segment_id": "seg-1"}),
            LCDocument(page_content="seg-2", metadata={"segment_id": "seg-2"}),
        ]

        service._completed(document, lc_segments)

        assert len(session.update_query.payloads) == 1
        payload = session.update_query.payloads[0]
        assert payload["status"] == SegmentStatus.COMPLETED.value
        assert payload["enabled"] is True
        assert any(
            target is document and kwargs.get("status") == DocumentStatus.COMPLETED.value
            for target, kwargs in updates
        )


def test_segment_frame_falls_back_to_window_midpoint_for_timeline_segment():
    """时间线段（无 time_offset）应回退 (start_sec+end_sec)/2 作为定位坐标。"""
    from types import SimpleNamespace

    from internal.service.knowledge_indexing_service import KnowledgeIndexingService

    segment = SimpleNamespace(
        metadata_={
            "media_type": "video",
            "frame_url": "key-frame-1.jpg",
            "source": "vision_timeline",
            "start_sec": 3.2,
            "end_sec": 8.7,
        }
    )

    frame = KnowledgeIndexingService._segment_frame(segment)

    assert frame is not None
    assert frame["time_offset"] == pytest.approx(5.95)
    assert frame["frame_url"] == "key-frame-1.jpg"


def test_segment_frame_keeps_explicit_time_offset_when_present():
    """逐帧段仍读 time_offset，不受 start/end 影响。"""
    from types import SimpleNamespace

    from internal.service.knowledge_indexing_service import KnowledgeIndexingService

    segment = SimpleNamespace(
        metadata_={"media_type": "video", "frame_url": "k.jpg", "time_offset": 4.0}
    )

    frame = KnowledgeIndexingService._segment_frame(segment)

    assert frame["time_offset"] == 4.0


# ---------------------------------------------------------------------------
# Markdown 分段：结构保护（围栏 / 表格 / 标题 / 小文档整段保留）
# ---------------------------------------------------------------------------

_MARKDOWN_SEPARATORS = ["\n\n", "\n", "。|！|？", r"\.\s|\!\s|\?\s", " ", ""]


def _split_markdown(text: str, chunk_size: int = 500, chunk_overlap: int = 0) -> list[str]:
    return KnowledgeIndexingService._split_markdown_text(
        text,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        # 用字符长度作为 token 近似，便于精确构造超长边界
        length_function=len,
        fallback_separators=_MARKDOWN_SEPARATORS,
    )


def test_markdown_splitter_keeps_small_document_in_one_segment():
    """小文档整段保留，标题/表格/围栏/列表/链接一个都不丢。"""
    text = (
        "# 标题\n\n"
        "## 子标题\n\n"
        "| 字段 | 说明 |\n| --- | --- |\n| a | 1 |\n\n"
        "```json\n{\"name\": \"demo\"}\n```\n\n"
        "- 列表项\n\n"
        "[链接](https://example.com/docs)\n"
    )

    chunks = _split_markdown(text)

    assert len(chunks) == 1
    assert chunks[0].startswith("# 标题")
    assert "| --- |" in chunks[0]
    assert "```json" in chunks[0]
    assert "- 列表项" in chunks[0]
    assert "[链接](https://example.com/docs)" in chunks[0]


def test_markdown_splitter_never_cuts_inside_code_fence():
    """超长围栏按行拆分，每片都重新包裹原围栏与语言标记。"""
    code_lines = [f'  "key{i}": {i},' for i in range(80)]
    text = "# 代码示例\n\n```json\n{\n" + "\n".join(code_lines) + "\n}\n```\n\n" + "正文段落。" * 120

    chunks = _split_markdown(text, chunk_size=200)

    assert len(chunks) > 1
    for chunk in chunks:
        # 每段围栏必须成对，不能出现「只开不关」
        assert chunk.count("```") % 2 == 0
    code_text = "\n".join(chunk for chunk in chunks if "```json" in chunk)
    for line in code_lines:
        assert line in code_text
    # 围栏块不能被普通段落合并后丢掉语言标记
    assert "```json" in chunks[0]


def test_markdown_splitter_never_cuts_inside_table():
    """超长表格按行拆分，每片重复表头与分隔行，行内容保持完整。"""
    rows = [f"| row{i} | value{i} |" for i in range(80)]
    text = "| name | value |\n| --- | --- |\n" + "\n".join(rows)

    chunks = _split_markdown(text, chunk_size=200)

    assert len(chunks) > 1
    for chunk in chunks:
        assert "| name | value |" in chunk
        assert "| --- |" in chunk
    all_text = "\n".join(chunks)
    for row in rows:
        assert row in all_text


def test_markdown_splitter_merges_heading_only_segment():
    """只含标题的分段会并入下一段，避免出现无正文的碎片。"""
    text = "# 孤立标题\n\n" + "正文内容。" * 40

    chunks = _split_markdown(text, chunk_size=50)

    assert len(chunks) >= 1
    assert all(chunk.strip() != "# 孤立标题" for chunk in chunks)
    assert chunks[0].startswith("# 孤立标题")


def test_is_markdown_document_recognizes_source_extension():
    assert KnowledgeIndexingService._is_markdown_document(
        LCDocument(page_content="x", metadata={"source": "/tmp/demo.md"})
    ) is True
    assert KnowledgeIndexingService._is_markdown_document(
        LCDocument(page_content="x", metadata={"file_extension": ".markdown"})
    ) is True
    assert KnowledgeIndexingService._is_markdown_document(
        LCDocument(page_content="x", metadata={"source": "/tmp/demo.txt"})
    ) is False


def test_markdown_splitter_does_not_duplicate_heading_on_overlap():
    """标题段与下一段做重叠时不能把标题复制两遍。"""
    code = "\n".join(f'  "k{i}": "{i}",' for i in range(20))
    text = f"# H1\n\n## H2\n\n```json\n{{\n{code}\n}}\n```"

    chunks = _split_markdown(text, chunk_size=80, chunk_overlap=50)

    assert chunks[0].count("# H1") == 1
    assert chunks[0].count("## H2") == 1
    assert chunks[0].count("```") % 2 == 0


def test_clear_existing_text_segments_removes_old_segments_and_vectors():
    existing_a = SimpleNamespace(id=uuid4(), knowledge_document_id=uuid4())
    existing_b = SimpleNamespace(id=uuid4(), knowledge_document_id=existing_a.knowledge_document_id)

    class _Query:
        def filter(self, *_a, **_kw):
            return self

        def all(self):
            return [existing_a, existing_b]

    session = SimpleNamespace(query=lambda *_a, **_kw: _Query())
    service = _build_service(db=SimpleNamespace(session=session))
    removed_vectors = []
    deleted = []
    service.knowledge_vector_service = SimpleNamespace(
        remove_segment=lambda seg: removed_vectors.append(seg.id)
    )
    service.delete = lambda instance: deleted.append(instance)

    service._clear_existing_text_segments(SimpleNamespace(id=existing_a.knowledge_document_id))

    assert removed_vectors == [existing_a.id, existing_b.id]
    assert deleted == [existing_a, existing_b]

def test_segment_visual_frame_supports_image_source_without_video_fields():
    from internal.model import KnowledgeSegment

    seg = SimpleNamespace(
        id=uuid4(),
        metadata_={
            "media_type": "image",
            "frame_url": "2026/12/img.png",
            "scene_index": 1,
            "frame_is_source": True,
        },
    )
    frame = KnowledgeIndexingService._segment_visual_frame(seg)
    assert frame == {
        "segment_id": str(seg.id),
        "frame_url": "2026/12/img.png",
        "scene_index": 1,
        "time_offset": 0.0,
    }


def test_release_stale_frames_skips_image_source_upload(monkeypatch):
    from internal.model import KnowledgeSegment

    doc = SimpleNamespace(id=uuid4(), knowledge_base_id=uuid4())
    image_seg = SimpleNamespace(
        metadata_={
            "media_type": "image",
            "frame_url": "source/image.png",
            "frame_is_source": True,
        }
    )
    deleted = []
    service = _build_service()
    service.delete = lambda instance: deleted.append(instance)
    monkeypatch.setattr(service, "_delete_frame_object", lambda *a, **k: deleted.append("object"))
    service._release_stale_frames(doc, [image_seg])
    assert deleted == []


def test_index_segments_batch_prefers_vector_service_batch_method():
    calls = []

    class _BatchVectorService:
        def index_segments(self, segments, knowledge_base):
            calls.append(("batch", [s.id for s in segments], knowledge_base.id))
            return [str(s.id) for s in segments]

        def index_segment(self, *_a, **_kw):
            calls.append(("single",))

    service = _build_service()
    service.knowledge_vector_service = _BatchVectorService()
    kb = SimpleNamespace(id=uuid4())
    segs = [SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())]

    service._index_segments_batch(segs, kb)

    assert calls == [("batch", [s.id for s in segs], kb.id)]
