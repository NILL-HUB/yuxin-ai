"""编号精确检索：REQ-011 / SF1234567890 这类 token 必须能精确命中。

背景（2026-11-21 实测）：20 章规格书里查「REQ-011 要几个工作日」，
hybrid 命中第 9/15 章（jieba 把编号切碎、向量对编号无语义），
而「第11章」「11 个工作日」都能命中 → 编号是唯一失效的查询形态。
新增一路 LIKE 精确匹配置顶后 4/4 命中。
"""

from internal.service.retrieval_service import RetrievalService


def test_extract_prefixed_code():
    assert RetrievalService._extract_code_tokens("REQ-011 要在几个工作日内完成评审？") == ["REQ-011"]


def test_extract_long_digits():
    assert "SF1234567890" in RetrievalService._extract_code_tokens("帮我查 SF1234567890 到哪了")


def test_extract_underscore_and_multiple():
    tokens = RetrievalService._extract_code_tokens("对比 ORD_2026_001 和 REQ-013 的差异")
    assert any("ORD" in t for t in tokens)


def test_year_is_ignored():
    assert RetrievalService._extract_code_tokens("2026 年的目标是什么") == []


def test_plain_text_has_no_codes():
    assert RetrievalService._extract_code_tokens("这个月花了多少钱") == []

def test_code_token_docs_use_canonical_metadata_keys():
    from types import SimpleNamespace
    from uuid import uuid4

    from internal.service.retrieval_service import RetrievalService

    svc = RetrievalService.__new__(RetrievalService)
    row = SimpleNamespace(
        id=uuid4(),
        content="REQ-011 工期 11 个工作日",
        knowledge_document_id=uuid4(),
        knowledge_base_id=uuid4(),
    )

    class _Q:
        def filter(self, *_a, **_kw):
            return self

        def limit(self, *_a, **_kw):
            return self

        def all(self):
            return [row]

    svc.db = SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_kw: _Q()))

    docs = svc._code_token_search_knowledge_base([uuid4()], "REQ-011", 5)

    assert docs[0].metadata["knowledge_document_id"] == str(row.knowledge_document_id)
    assert docs[0].metadata["retrieval"] == "code_token"
    assert docs[0].metadata["source"] == "knowledge_base"
