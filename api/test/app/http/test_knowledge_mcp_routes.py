"""用户端知识库与 MCP 路由测试：usage 路由与文档 schema 媒体字段。"""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import app.http.asgi_app as asgi_app
from app.http import knowledge_mcp_routes, support
from internal.service.storage_quota_service import StorageQuotaService

# register_routes 幂等；若 asgi_app 已注册则直接复用既有路由对象，
# 测试只需替换模块命名空间的 _resolve_account / support._get_service。
knowledge_mcp_routes.register_routes(asgi_app.quart_app)


def _setup(monkeypatch, service=None):
    """打桩路由依赖：账号解析 + 服务解析。

    knowledge_mcp_routes 持有 _resolve_account（按值导入）与 _get_service
    （转发 support），故两条都要打桩。
    """
    account = SimpleNamespace(id=uuid4())

    async def _fake_resolve_account(account_id_override=None):
        return account, None

    monkeypatch.setattr(knowledge_mcp_routes, "_resolve_account", _fake_resolve_account)
    monkeypatch.setattr(
        support, "_get_service", lambda cls: service if cls is StorageQuotaService else None
    )
    return account


class TestStorageUsageRoute:
    def test_route_registered(self):
        rules = [r.rule for r in asgi_app.quart_app.url_map.iter_rules()]
        assert "/space/storage/usage" in rules
        assert (
            "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/local-import" in rules
        )

    def test_storage_usage_returns_quota_summary(self, monkeypatch):
        """GET /space/storage/usage 返回 total/used/remaining/percent。"""
        calls = {}

        class _FakeQuota:
            def get_usage_summary(self, account_id, device_id=""):
                calls["account_id"] = account_id
                calls["device_id"] = device_id
                return {
                    "total_bytes": 100,
                    "used_bytes": 30,
                    "remaining_bytes": 70,
                    "usage_percent": 30.0,
                }

        account = _setup(monkeypatch, service=_FakeQuota())

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get("/space/storage/usage")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"] == {
            "total_bytes": 100,
            "used_bytes": 30,
            "remaining_bytes": 70,
            "usage_percent": 30.0,
        }
        assert calls["account_id"] == account.id
        assert calls["device_id"] == ""


class _FakeDocModel:
    """构造 schema pre_dump 所需最小属性的假 KnowledgeDocument。"""

    def __init__(self, **kw):
        for key, value in kw.items():
            setattr(self, key, value)


class TestDocumentMediaFields:
    def test_document_list_includes_media_fields(self, monkeypatch):
        """文档列表响应应带 media_type/content_type/parse_profile，网格据此渲染。"""
        from datetime import UTC, datetime

        from internal.service import KnowledgeBaseService

        fake_doc = _FakeDocModel(
            id=uuid4(),
            name="demo.mp4",
            media_type="video",
            content_type="document",
            parse_profile={"video_frame_count": 12},
            character_count=120,
            segment_count=3,
            status="completed",
            error="",
            updated_at=datetime.now(UTC),
            created_at=datetime.now(UTC),
        )
        from dataclasses import dataclass

        @dataclass
        class Paginator:
            current_page: int = 1
            page_size: int = 20
            total_page: int = 1
            total_record: int = 1

        paginator = Paginator()

        class _FakeKb:
            @staticmethod
            def get_documents_with_page(knowledge_base_id, req, account):
                return [fake_doc], paginator

        account = _setup(monkeypatch, service=None)
        monkeypatch.setattr(
            support, "_get_service",
            lambda cls: _FakeKb() if cls is KnowledgeBaseService else None,
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/space/knowledge-bases/{uuid4()}/documents")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 200
        item = payload["data"]["list"][0]
        assert item["media_type"] == "video"
        assert item["content_type"] == "document"
        assert item["parse_profile"] == {"video_frame_count": 12}
        assert item["segment_count"] == 3

    def test_documents_with_page_filters_by_partition(self, monkeypatch):
        """GET .../documents?partition_id=... 应将分区 id 透传进服务请求。"""
        from datetime import UTC, datetime

        from internal.service import KnowledgeBaseService

        fake_doc = _FakeDocModel(
            id=uuid4(),
            name="a.txt",
            media_type="document",
            content_type="document",
            parse_profile={},
            character_count=10,
            status="completed",
            error="",
            updated_at=datetime.now(UTC),
            created_at=datetime.now(UTC),
        )
        from dataclasses import dataclass

        @dataclass
        class Paginator:
            current_page: int = 1
            page_size: int = 20
            total_page: int = 1
            total_record: int = 1

        received = {}

        class _FakeKb:
            @staticmethod
            def get_documents_with_page(knowledge_base_id, req, account):
                received["partition_id"] = req.partition_id.data
                return [fake_doc], Paginator()

        _setup(monkeypatch, service=None)
        monkeypatch.setattr(
            support, "_get_service",
            lambda cls: _FakeKb() if cls is KnowledgeBaseService else None,
        )

        target_partition = uuid4()

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/space/knowledge-bases/{uuid4()}/documents?partition_id={target_partition}"
                )
                return resp, await resp.json

        resp, _ = asyncio.run(_run())

        assert resp.status_code == 200
        assert received["partition_id"] == target_partition

    def test_documents_with_page_passes_status_and_media_type_filters(self, monkeypatch):
        """GET .../documents?status=&media_type= 应透传筛选参数，非法值返回 400。"""
        from dataclasses import dataclass
        from datetime import UTC, datetime

        from internal.service import KnowledgeBaseService

        fake_doc = _FakeDocModel(
            id=uuid4(),
            name="a.txt",
            media_type="document",
            content_type="document",
            parse_profile={},
            character_count=10,
            status="completed",
            error="",
            updated_at=datetime.now(UTC),
            created_at=datetime.now(UTC),
        )

        @dataclass
        class Paginator:
            current_page: int = 1
            page_size: int = 20
            total_page: int = 1
            total_record: int = 1

        received = {}

        class _FakeKb:
            @staticmethod
            def get_documents_with_page(knowledge_base_id, req, account):
                received["status"] = req.status.data
                received["media_type"] = req.media_type.data
                return [fake_doc], Paginator()

        _setup(monkeypatch, service=None)
        monkeypatch.setattr(
            support,
            "_get_service",
            lambda cls: _FakeKb() if cls is KnowledgeBaseService else None,
        )

        async def _run_ok():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/space/knowledge-bases/{uuid4()}/documents?status=completed&media_type=document"
                )
                return resp, await resp.json

        resp, _ = asyncio.run(_run_ok())
        assert resp.status_code == 200
        assert received == {"status": "completed", "media_type": "document"}

        async def _run_bad_status():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/space/knowledge-bases/{uuid4()}/documents?status=unknown"
                )
                return resp, await resp.json

        bad_resp, bad_payload = asyncio.run(_run_bad_status())
        assert bad_resp.status_code == 400
        assert bad_payload["code"] == "validate_error"

    def test_document_detail_includes_media_fields(self, monkeypatch):
        """文档详情响应应带媒体字段。"""
        from datetime import UTC, datetime

        from internal.service import KnowledgeBaseService

        fake_doc = _FakeDocModel(
            id=uuid4(),
            knowledge_base_id=uuid4(),
            name="audio.mp3",
            media_type="audio",
            content_type="document",
            parse_profile={},
            character_count=50,
            segment_count=1,
            status="completed",
            error="",
            updated_at=datetime.now(UTC),
            created_at=datetime.now(UTC),
        )

        class _FakeKb:
            @staticmethod
            def get_document_detail(knowledge_base_id, document_id, account):
                return fake_doc

        _setup(monkeypatch, service=None)
        monkeypatch.setattr(
            support, "_get_service",
            lambda cls: _FakeKb() if cls is KnowledgeBaseService else None,
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 200
        item = payload["data"]
        assert item["media_type"] == "audio"
        assert item["parse_profile"] == {}


class TestReassembleDocumentRoute:
    def test_route_registered(self):
        rules = [r.rule for r in asgi_app.quart_app.url_map.iter_rules()]
        assert "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/reassemble" in rules

    def test_reassemble_dispatches_task_with_clips(self, monkeypatch):
        """合法 clips 应派发 video_reassemble_task（同步 delay 在 _to_thread 内）。"""
        from internal.task import video_edit_tasks as tasks_module

        captured = {}

        class _Task:
            @staticmethod
            def delay(*args, **kwargs):
                captured["args"] = args
                return SimpleNamespace(id="task-re")

        account = _setup(monkeypatch)
        monkeypatch.setattr(tasks_module, "video_reassemble_task", _Task)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}/reassemble",
                    json={"clips": [{"document_id": str(uuid4()), "segment_index": 2}], "name": "重排"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["task_id"] == "task-re"
        assert captured["args"][1] == "重排" or captured["args"][3] == "重排"

    def test_reassemble_rejects_empty_clips(self, monkeypatch):
        account = _setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}/reassemble",
                    json={"clips": []},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 400
        assert "至少需要一个片段" in payload["message"]

    def test_reassemble_rejects_clip_without_document_id(self, monkeypatch):
        account = _setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}/reassemble",
                    json={"clips": [{"segment_index": 1}]},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 400
        assert "document_id" in payload["message"]

class TestUpdateSegmentRoute:
    """片段启停/编辑路由：字段契约必须与 UpdateKnowledgeSegmentReq（enabled/content）一致。

    历史 bug：路由构造 is_enabled，服务读 req.enabled → 必 500；且 content 缺省
    被补成 ""，只切启停会把内容清空。
    """

    def test_route_registered(self):
        rules = [r.rule for r in asgi_app.quart_app.url_map.iter_rules()]
        assert (
            "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>"
            "/segments/<uuid:segment_id>" in rules
        )

    def test_toggle_enabled_passes_enabled_and_none_content(self, monkeypatch):
        from internal.service import KnowledgeBaseService

        captured = {}

        class _FakeKb:
            @staticmethod
            def update_segment(knowledge_base_id, document_id, segment_id, req, account):
                captured["enabled"] = req.enabled.data
                captured["content"] = req.content.data

        _setup(monkeypatch, service=None)
        monkeypatch.setattr(
            support, "_get_service",
            lambda cls: _FakeKb() if cls is KnowledgeBaseService else None,
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}/segments/{uuid4()}",
                    json={"enabled": False},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert captured == {"enabled": False, "content": None}

    def test_content_edit_passes_content_and_none_enabled(self, monkeypatch):
        from internal.service import KnowledgeBaseService

        captured = {}

        class _FakeKb:
            @staticmethod
            def update_segment(knowledge_base_id, document_id, segment_id, req, account):
                captured["enabled"] = req.enabled.data
                captured["content"] = req.content.data

        _setup(monkeypatch, service=None)
        monkeypatch.setattr(
            support, "_get_service",
            lambda cls: _FakeKb() if cls is KnowledgeBaseService else None,
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}/segments/{uuid4()}",
                    json={"content": "新内容"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert captured == {"enabled": None, "content": "新内容"}

    def test_invalid_enabled_type_returns_validate_error(self, monkeypatch):
        _setup(monkeypatch, service=None)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/space/knowledge-bases/{uuid4()}/documents/{uuid4()}/segments/{uuid4()}",
                    json={"enabled": "maybe"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())

        assert resp.status_code == 400
        assert payload["code"] == "validate_error"
