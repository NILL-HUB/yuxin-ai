"""删除知识库文档不能误删仍被文件中心引用的物理文件。"""

from types import SimpleNamespace
from uuid import uuid4

from internal.service.knowledge_base_service import KnowledgeBaseService


class _Query:
    def __init__(self, first_value):
        self.first_value = first_value

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self.first_value


def _service(*first_values):
    service = KnowledgeBaseService.__new__(KnowledgeBaseService)
    queue = list(first_values)
    service.db = SimpleNamespace(
        session=SimpleNamespace(query=lambda *_a, **_kw: _Query(queue.pop(0)))
    )
    return service


def test_file_center_reference_blocks_upload_delete():
    service = _service(uuid4())
    assert service._upload_file_referenced_elsewhere(uuid4()) is True


def test_other_knowledge_document_reference_blocks_upload_delete():
    service = _service(None, uuid4())
    assert service._upload_file_referenced_elsewhere(uuid4()) is True


def test_unreferenced_upload_can_be_deleted_with_document():
    service = _service(None, None)
    assert service._upload_file_referenced_elsewhere(uuid4()) is False
