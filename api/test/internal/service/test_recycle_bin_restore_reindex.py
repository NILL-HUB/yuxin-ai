"""回收站恢复后重建向量索引。

删除入回收站时向量已从维度分表移除；恢复只回填分段记录。若不重建，恢复的
知识库/文档只剩全文检索通道，语义召回缺失（恢复价值被削弱）。
"""
from types import SimpleNamespace

from internal.service import recycle_bin_service
from internal.service.knowledge_indexing_service import KnowledgeIndexingService
from internal.service.recycle_bin_service import RecycleBinService
from internal.task import knowledge_indexing_tasks


class _RowQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def all(self):
        return self.rows


class _Session:
    def __init__(self, rows):
        self.rows = rows

    def query(self, *_args, **_kwargs):
        return _RowQuery(self.rows)


def _item(**overrides):
    base = {
        "resource_type": "knowledge_document",
        "resource_id": "doc-1",
        "snapshot": {},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_dispatch_reindex_for_knowledge_document(monkeypatch):
    dispatched = []
    monkeypatch.setattr(
        knowledge_indexing_tasks.reindex_restored_document_vectors_task,
        "delay",
        lambda doc_ids: dispatched.append(doc_ids),
    )

    RecycleBinService()._dispatch_restore_vector_reindex(_item())

    assert dispatched == [["doc-1"]]


def test_dispatch_reindex_for_knowledge_base_queries_restored_documents(monkeypatch):
    dispatched = []
    monkeypatch.setattr(
        knowledge_indexing_tasks.reindex_restored_document_vectors_task,
        "delay",
        lambda doc_ids: dispatched.append(doc_ids),
    )
    monkeypatch.setattr(
        recycle_bin_service,
        "db",
        SimpleNamespace(session=_Session([("doc-a",), ("doc-b",)])),
    )

    RecycleBinService()._dispatch_restore_vector_reindex(
        _item(resource_type="knowledge_base", resource_id="kb-1")
    )

    assert dispatched == [["doc-a", "doc-b"]]


def test_dispatch_reindex_for_system_prompt_uses_snapshot_document(monkeypatch):
    dispatched = []
    monkeypatch.setattr(
        knowledge_indexing_tasks.reindex_restored_document_vectors_task,
        "delay",
        lambda doc_ids: dispatched.append(doc_ids),
    )

    RecycleBinService()._dispatch_restore_vector_reindex(
        _item(
            resource_type="system_prompt",
            resource_id="agent_system_prompt_template",
            snapshot={"document": {"id": "doc-prompt"}},
        )
    )

    assert dispatched == [["doc-prompt"]]


def test_dispatch_reindex_skips_unrelated_resource_type(monkeypatch):
    dispatched = []
    monkeypatch.setattr(
        knowledge_indexing_tasks.reindex_restored_document_vectors_task,
        "delay",
        lambda doc_ids: dispatched.append(doc_ids),
    )

    RecycleBinService()._dispatch_restore_vector_reindex(
        _item(resource_type="schedule_task", resource_id="task-1")
    )

    assert dispatched == []


def test_dispatch_reindex_failure_does_not_break_restore(monkeypatch):
    def _raise(_doc_ids):
        raise RuntimeError("celery down")

    monkeypatch.setattr(
        knowledge_indexing_tasks.reindex_restored_document_vectors_task,
        "delay",
        _raise,
    )

    # 不抛异常即为通过
    RecycleBinService()._dispatch_restore_vector_reindex(_item())


def test_reindex_document_vectors_embeds_segments_and_visual_vectors():
    kb = SimpleNamespace(id="kb-1")
    doc = SimpleNamespace(id="doc-1", knowledge_base=kb)
    segments = [
        SimpleNamespace(id="s1", position=1, metadata_={"frame_url": "frames/1.jpg"}),
        SimpleNamespace(id="s2", position=2, metadata_={}),
    ]
    indexed: list[tuple[str, str]] = []
    visual: list[tuple[str, int]] = []
    fake_self = SimpleNamespace(
        get=lambda _model, _doc_id: doc,
        db=SimpleNamespace(session=_Session(segments)),
        knowledge_vector_service=SimpleNamespace(
            index_segment=lambda segment, knowledge_base: indexed.append(
                (segment.id, knowledge_base.id)
            )
        ),
        visual_embedding_service=object(),
        cos_service=object(),
        _index_visual_vectors=lambda document, segs: visual.append(
            (document.id, len(segs))
        ),
    )

    result = KnowledgeIndexingService.reindex_document_vectors(fake_self, "doc-1")

    assert indexed == [("s1", "kb-1"), ("s2", "kb-1")]
    assert visual == [("doc-1", 2)]
    assert result == {
        "document_id": "doc-1",
        "segments": 2,
        "visual_reindexed": True,
    }


def test_reindex_document_vectors_skips_visual_when_no_frames():
    kb = SimpleNamespace(id="kb-1")
    doc = SimpleNamespace(id="doc-1", knowledge_base=kb)
    segments = [SimpleNamespace(id="s1", position=1, metadata_={})]
    visual: list[tuple[str, int]] = []
    fake_self = SimpleNamespace(
        get=lambda _model, _doc_id: doc,
        db=SimpleNamespace(session=_Session(segments)),
        knowledge_vector_service=SimpleNamespace(index_segment=lambda *_a: None),
        visual_embedding_service=object(),
        cos_service=object(),
        _index_visual_vectors=lambda document, segs: visual.append(
            (document.id, len(segs))
        ),
    )

    result = KnowledgeIndexingService.reindex_document_vectors(fake_self, "doc-1")

    assert visual == []
    assert result["visual_reindexed"] is False
    assert result["segments"] == 1


def test_reindex_document_vectors_returns_zero_when_document_missing():
    fake_self = SimpleNamespace(
        get=lambda _model, _doc_id: None,
        db=SimpleNamespace(session=_Session([])),
        knowledge_vector_service=SimpleNamespace(index_segment=lambda *_a: None),
        _index_visual_vectors=lambda *_a: None,
    )

    result = KnowledgeIndexingService.reindex_document_vectors(fake_self, "doc-x")

    assert result["segments"] == 0
    assert result["reason"] == "document_not_found"
