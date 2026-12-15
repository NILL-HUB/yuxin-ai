"""search_knowledge_base 工具过滤参数测试。"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.retrieval_service import RetrievalFilter, RetrievalService


class _AppStub:
    class app_context:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False


def _service(captured):
    svc = RetrievalService.__new__(RetrievalService)

    def _fake_layered_search(
        account_id, query, knowledge_base_ids,
        retrieval_config=None, top_k_per_layer=None, retrieval_filter=None,
    ):
        captured["retrieval_config"] = retrieval_config or {}
        captured["retrieval_filter"] = retrieval_filter
        captured["kb_ids"] = list(knowledge_base_ids)
        return []

    svc.layered_search = _fake_layered_search
    return svc


class TestRetrievalToolFilters:
    def test_tool_schema_exposes_filter_fields(self):
        svc = _service({})
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        props = tool.args_schema.model_json_schema()["properties"]
        for field in ("query", "knowledge_base_id", "partition_id", "media_types", "tags", "score_threshold"):
            assert field in props, f"工具入参缺少 {field}"

    def test_tool_builds_retrieval_filter_from_args(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())
        partition_id = uuid4()

        tool.invoke({
            "query": "找几段讲卖点的视频",
            "partition_id": str(partition_id),
            "media_types": ["video"],
            "tags": ["产品A"],
            "score_threshold": 0.3,
        })

        spec = captured["retrieval_filter"]
        assert isinstance(spec, RetrievalFilter)
        assert str(spec.partition_id) == str(partition_id)
        assert spec.media_types == ["video"]
        assert spec.score_threshold == 0.3

    def test_tool_tags_are_resolved_to_tag_ids(self):
        captured = {}
        svc = _service(captured)
        tag_id = uuid4()
        svc.knowledge_tag_service = SimpleNamespace(
            resolve_tag_ids_by_names=lambda names: [tag_id]
        )
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        tool.invoke({"query": "q", "tags": ["产品A"]})

        assert captured["retrieval_filter"].tag_ids == [tag_id]

    def test_tool_accepts_omitted_optional_filters(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        tool.invoke({"query": "随便搜搜"})

        spec = captured["retrieval_filter"]
        assert spec is None or (
            spec.partition_id is None
            and not spec.media_types
            and not spec.tag_ids
            and spec.score_threshold is None
        )

    def test_tool_ignores_blank_tag_names(self):
        captured = {}
        svc = _service(captured)
        svc.knowledge_tag_service = SimpleNamespace(
            resolve_tag_ids_by_names=lambda names: []
        )
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        tool.invoke({"query": "q", "tags": ["  ", ""]})

        spec = captured["retrieval_filter"]
        assert spec is None or not spec.tag_ids

    def test_tool_fails_closed_when_tag_names_match_nothing(self):
        """标签名一个都解析不到时必须 fail closed。

        真实生效点在检索层：filter.tag_ids == [] 会让检索直接返回空
        （绝不能因空列表是 falsy 就退化成「不过滤」而召回全库）。
        因此这里断言两件事：
        1. tag_ids 必须保留为空列表语义，而不是被丢弃成 None；
        2. 调用方拿到的是「没有检索到」提示，而不是全库内容。
        """
        captured = {}
        svc = _service(captured)
        svc.knowledge_tag_service = SimpleNamespace(
            resolve_tag_ids_by_names=lambda names: []
        )
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({"query": "q", "tags": ["根本不存在的标签"]})

        spec = captured.get("retrieval_filter")
        assert spec is not None, "带标签名的检索必须带上过滤条件，不能整体丢弃"
        assert spec.tag_ids == [], "解析不到的标签必须保留为空列表以触发 fail closed"
        assert "没有" in result

    def test_tool_can_scope_to_dynamic_knowledge_base_owned_by_account(self):
        """对话内新建的知识库不在绑定列表里：允许按 ID 限定，但必须校验归属。"""
        captured = {}
        svc = _service(captured)
        owned_kb_id = uuid4()
        bound_kb_id = uuid4()
        account_id = uuid4()

        class _Query:
            def filter(self, *_args, **_kwargs):
                return self

            def first(self):
                return SimpleNamespace(
                    id=owned_kb_id,
                    owner_account_id=account_id,
                    knowledge_scope="user_content",
                )

        svc.db = SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_kw: _Query()))
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [bound_kb_id], account_id)

        tool.invoke({"query": "q", "knowledge_base_id": str(owned_kb_id)})

        assert captured["kb_ids"] == [owned_kb_id]

    def test_tool_rejects_knowledge_base_not_owned_by_account(self):
        captured = {}
        svc = _service(captured)

        class _Query:
            def filter(self, *_args, **_kwargs):
                return self

            def first(self):
                return None

        svc.db = SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_kw: _Query()))
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({"query": "q", "knowledge_base_id": str(uuid4())})

        assert "未找到你名下的该知识库" in result
        assert "kb_ids" not in captured

    def test_tool_rejects_invalid_knowledge_base_id(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({"query": "q", "knowledge_base_id": "测试知识库-1103"})

        assert "知识库 ID 不合法" in result
        assert "kb_ids" not in captured

    def test_tool_rejects_invalid_partition_id_instead_of_searching_all(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({"query": "q", "partition_id": "测试知识库-1103"})

        assert "分区 ID 不合法" in result
        assert "retrieval_filter" not in captured

    def test_tool_passes_retrieval_config_unchanged(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(
            _AppStub(), [uuid4()], uuid4(), retrieval_strategy="semantic", k=7
        )

        tool.invoke({"query": "q"})

        assert captured["retrieval_config"]["retrieval_strategy"] == "semantic"
        assert captured["retrieval_config"]["k"] == 7


class TestLayeredSearchAcceptsFilter:
    def test_filter_reaches_search_in_knowledge_base(self):
        svc = RetrievalService.__new__(RetrievalService)
        base = SimpleNamespace(id=uuid4(), knowledge_scope="user_content", enabled=True)
        seen = {}

        class _Query:
            def filter(self, *_a, **_kw):
                return self

            def all(self):
                return [base]

        svc.db = SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_kw: _Query()))

        def _fake_search(**kwargs):
            seen.update(kwargs)
            return []

        svc.search_in_knowledge_base = _fake_search
        spec = RetrievalFilter(media_types=["video"])

        svc.layered_search(uuid4(), "q", [base.id], retrieval_filter=spec)

        assert seen["retrieval_filter"] is spec


class TestPrecisionRetrievalEnhancements:
    def test_tool_schema_exposes_precision_fields(self):
        svc = _service({})
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())
        props = tool.args_schema.model_json_schema()["properties"]
        for field in (
            "document_id",
            "image_url",
            "k",
            "retrieval_strategy",
            "time_start",
            "time_end",
        ):
            assert field in props, f"工具入参缺少 {field}"

    def test_tool_requires_query_or_image_url(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({})

        assert "至少提供" in result
        assert "retrieval_filter" not in captured

    def test_tool_passes_document_time_filter_and_overrides(self):
        captured = {}
        svc = _service(captured)
        doc_id = uuid4()
        tool = svc.create_knowledge_retrieval_tool(
            _AppStub(), [uuid4()], uuid4(), retrieval_strategy="semantic", k=4,
            default_score_threshold=0.25,
        )

        tool.invoke(
            {
                "query": "q",
                "document_id": str(doc_id),
                "time_start": 10,
                "time_end": 25,
                "k": 9,
                "retrieval_strategy": "full_text",
            }
        )

        spec = captured["retrieval_filter"]
        assert spec.document_id == doc_id
        assert spec.time_start == 10
        assert spec.time_end == 25
        assert spec.score_threshold == 0.25
        assert captured["retrieval_config"]["retrieval_strategy"] == "full_text"
        assert captured["retrieval_config"]["k"] == 9

    def test_tool_rejects_invalid_document_id(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({"query": "q", "document_id": "not-a-uuid"})

        assert "素材 ID 不合法" in result
        assert "retrieval_filter" not in captured

    def test_tool_rejects_invalid_retrieval_strategy(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())

        result = tool.invoke({"query": "q", "retrieval_strategy": "magic"})

        assert "retrieval_strategy 取值不合法" in result

    def test_tool_returns_structured_json_with_names_and_metadata(self):
        import json
        from internal.service.retrieval_service import SearchResult

        captured = {}
        kb_id = uuid4()
        base_id = uuid4()
        doc_id = uuid4()
        seg_id = uuid4()
        svc = _service(captured)

        def _fake_layered_search(**kwargs):
            return [SearchResult(
                content="卖点片段",
                score=0.82,
                knowledge_base_id=str(base_id),
                knowledge_scope="user_content",
                document_id=str(doc_id),
                segment_id=str(seg_id),
                metadata={
                    "retrieval": "hybrid",
                    "start_sec": 12.0,
                    "end_sec": 18.5,
                    "frame_url": "https://cdn/frame.jpg",
                    "scene_index": 3,
                    "media_type": "video",
                },
            )]

        svc.layered_search = _fake_layered_search

        class _Q:
            def __init__(self, rows):
                self._rows = rows

            def filter(self, *_a, **_kw):
                return self

            def all(self):
                return self._rows

        rows = [
            [(base_id, "视频素材库")],
            [(doc_id, "产品介绍.mp4")],
        ]
        svc.db = SimpleNamespace(
            session=SimpleNamespace(query=lambda *_a, **_kw: _Q(rows.pop(0)))
        )
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [kb_id], uuid4())

        payload = json.loads(tool.invoke({"query": "卖点"}))

        assert payload["ok"] is True
        assert payload["count"] == 1
        hit = payload["hits"][0]
        assert hit["knowledge_base_name"] == "视频素材库"
        assert hit["document_name"] == "产品介绍.mp4"
        assert hit["segment_id"] == str(seg_id)
        assert hit["start_sec"] == 12.0
        assert hit["end_sec"] == 18.5
        assert hit["frame_url"] == "https://cdn/frame.jpg"
        assert hit["scene_index"] == 3
        assert hit["retrieval"] == "hybrid"

    def test_tool_routes_image_url_to_visual_search(self):
        import json

        captured = {}
        svc = _service(captured)
        kb_id = uuid4()
        doc_id = uuid4()
        seg_id = uuid4()
        base = SimpleNamespace(id=kb_id, knowledge_scope="user_content")
        seen = {}

        def _search_by_image(**kwargs):
            seen.update(kwargs)
            return [{
                "content": "画面里有一只猫",
                "score": 0.91,
                "knowledge_document_id": str(doc_id),
                "segment_id": str(seg_id),
                "frame_url": "https://cdn/cat.jpg",
                "scene_index": 1,
            }]

        svc.visual_embedding_service = SimpleNamespace(search_by_image=_search_by_image)

        class _Q:
            def __init__(self, rows):
                self._rows = rows

            def filter(self, *_a, **_kw):
                return self

            def all(self):
                return self._rows

        rows = [
            [base],
            [(kb_id, "图片库")],
            [(doc_id, "猫.jpg")],
        ]
        svc.db = SimpleNamespace(
            session=SimpleNamespace(query=lambda *_a, **_kw: _Q(rows.pop(0)))
        )
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [kb_id], uuid4())

        payload = json.loads(
            tool.invoke({"image_url": "data:image/png;base64,AAAA", "k": 3})
        )

        assert payload["ok"] is True
        assert payload["hits"][0]["retrieval"] == "visual_image"
        assert payload["hits"][0]["frame_url"] == "https://cdn/cat.jpg"
        assert payload["hits"][0]["document_name"] == "猫.jpg"
        assert seen["knowledge_base_id"] == kb_id
        assert seen["limit"] >= 3


class TestImageGroupToolParam:
    def test_tool_rejects_invalid_image_group_id(self):
        captured = {}
        svc = _service(captured)
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())
        result = tool.invoke({"query": "q", "image_group_id": "bad-id"})
        assert "图片组 ID 不合法" in result
        assert "retrieval_filter" not in captured

    def test_tool_passes_image_group_filter(self):
        captured = {}
        svc = _service(captured)
        group_id = uuid4()
        tool = svc.create_knowledge_retrieval_tool(_AppStub(), [uuid4()], uuid4())
        tool.invoke({"query": "q", "image_group_id": str(group_id)})
        assert captured["retrieval_filter"].image_group_id == group_id
