from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.exc import ProgrammingError

from internal.service.mcp_service import McpService


@contextmanager
def _null_context():
    yield


def _field(value):
    return SimpleNamespace(data=value)


def _req(*, current_page=1, page_size=20, search_word="", category=""):
    return SimpleNamespace(
        current_page=_field(current_page),
        page_size=_field(page_size),
        search_word=_field(search_word),
        category=_field(category),
    )


def _build_catalog_provider():
    return SimpleNamespace(
            name="weather_gateway",
            provider_entity=SimpleNamespace(
                name="weather_gateway",
                label="天气 MCP",
                description="提供天气查询",
                icon="",
                background="#DBEAFE",
                category="productivity",
                transport="streamable_http",
                url="https://mcp.example.com",
                command="",
            headers=[],
            tool_names=[],
            args=[],
            env={},
            timeout_seconds=30,
            source_type="catalog",
            source_key="@modelscope/weather_gateway",
            source_url="https://www.modelscope.cn/mcp/servers/@modelscope/weather_gateway",
            created_at=1744848000,
            is_public=True,
        ),
    )


def _build_service(*, table_exists: bool, stub_catalog_payload: bool = True):
    catalog_provider = _build_catalog_provider()
    db = SimpleNamespace(
        session=SimpleNamespace(
            query=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("unexpected db query")),
        ),
        auto_commit=_null_context,
    )
    service = McpService(
        db=db,
        mcp_provider_manager=SimpleNamespace(
            get_providers=lambda: [catalog_provider],
            get_provider=lambda provider_name: catalog_provider if provider_name == catalog_provider.name else None,
        ),
        icon_generator_service=SimpleNamespace(generate_icon=lambda *_args, **_kwargs: "icon"),
    )
    service._has_mcp_provider_table = lambda: table_exists  # type: ignore[method-assign]
    if stub_catalog_payload:
        service._build_catalog_provider_payload = lambda _catalog_provider, include_tools=False: {
            "provider_key": "catalog::weather_gateway",
            "provider_id": "catalog::weather_gateway",
            "name": "weather_gateway",
            "label": "天气 MCP",
            "icon": "",
            "background": "#DBEAFE",
            "description": "提供天气查询",
            "category": "productivity",
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
            "command": "",
            "headers": [],
            "tool_names": [],
            "args": [],
            "env": {},
            "timeout_seconds": 30,
            "source_type": "catalog",
            "source_key": "@modelscope/weather_gateway",
            "source_url": "https://www.modelscope.cn/mcp/servers/@modelscope/weather_gateway",
            "creator_name": "ModelScope",
            "creator_avatar": "",
            "is_public": True,
            "is_bindable": True,
            "bind_reason": "",
            "published_at": 1744848000,
            "created_at": 1744848000,
            "updated_at": 1744848000,
            "tool_count": 0,
            "tools": [],
            "binding": {
                "name": "weather_gateway",
                "description": "提供天气查询",
                "transport": "streamable_http",
                "url": "https://mcp.example.com",
                "command": "",
                "enabled": True,
                "headers": [],
                "tool_names": [],
                "args": [],
                "env": {},
                "provider_key": "catalog::weather_gateway",
                "source_type": "catalog",
                "source_key": "@modelscope/weather_gateway",
                "source_url": "https://www.modelscope.cn/mcp/servers/@modelscope/weather_gateway",
                "label": "天气 MCP",
                "icon": "",
                "category": "productivity",
            },
        }
    return service


def test_get_public_mcp_providers_with_page_should_fallback_to_catalog_when_table_missing():
    service = _build_service(table_exists=False)

    providers, paginator = service.get_public_mcp_providers_with_page(_req(page_size=20))

    assert len(providers) == 1
    assert providers[0]["name"] == "weather_gateway"
    assert paginator.total_record == 1
    assert paginator.total_page == 1


def test_get_mcp_providers_with_page_should_return_empty_when_table_missing():
    service = _build_service(table_exists=False)

    providers, paginator = service.get_mcp_providers_with_page(_req(page_size=20), SimpleNamespace(id="account"))

    assert providers == []
    assert paginator.total_record == 0
    assert paginator.total_page == 0


def test_get_public_mcp_providers_with_page_should_support_catalog_integer_timestamps():
    service = _build_service(table_exists=False, stub_catalog_payload=False)

    providers, paginator = service.get_public_mcp_providers_with_page(_req(page_size=20))

    assert len(providers) == 1
    assert providers[0]["published_at"] == 1744848000
    assert providers[0]["created_at"] == 1744848000
    assert paginator.total_record == 1
    assert paginator.total_page == 1


def test_get_mcp_providers_with_page_should_return_empty_when_paginate_raises_missing_table():
    service = _build_service(table_exists=True)

    class _Query:
        def filter(self, *_args, **_kwargs):
            return self

        def order_by(self, *_args, **_kwargs):
            return self

        def paginate(self, *_args, **_kwargs):
            raise ProgrammingError("select 1", {}, SimpleNamespace(pgcode="42P01"))

    service.db.session = SimpleNamespace(query=lambda *_args, **_kwargs: _Query())

    providers, paginator = service.get_mcp_providers_with_page(_req(page_size=20), SimpleNamespace(id="account"))

    assert providers == []
    assert paginator.total_record == 0
    assert paginator.total_page == 0


# --------------------------------------------------------------------------- #
#  sync_mcp_tools：首次同步回填 provider.tool_names（工具池发现依赖该字段）
# --------------------------------------------------------------------------- #


def _build_sync_service(*, provider, tools):
    service = McpService(
        db=SimpleNamespace(
            session=SimpleNamespace(
                query=lambda *_args, **_kwargs: SimpleNamespace(
                    filter=lambda *_args, **_kwargs: SimpleNamespace(first=lambda: provider)
                )
            )
        ),
        mcp_provider_manager=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )
    service._provider_to_binding = lambda _provider: {"name": "demo"}  # type: ignore[method-assign]
    service._tool_factory = SimpleNamespace(
        probe_remote_tool_definitions=lambda _binding: SimpleNamespace(
            error=None, reason_code=None, tools=tools
        )
    )
    service._upsert_mcp_tools = lambda _provider, _tools: len(_tools)  # type: ignore[method-assign]
    sync_calls = []
    service._set_provider_sync = (  # type: ignore[method-assign]
        lambda _provider, status, error: sync_calls.append((status, error))
    )
    return service, sync_calls


def test_sync_should_backfill_tool_names_when_empty():
    provider = SimpleNamespace(id=uuid4(), tool_names=[])
    service, sync_calls = _build_sync_service(provider=provider, tools=[{"name": "Click"}, {"name": "Type"}])

    result = service.sync_mcp_tools(provider.id)

    assert provider.tool_names == ["Click", "Type"]
    assert result == {"synced": 2, "status": "ready", "error": ""}
    assert sync_calls == [("ready", "")]


def test_sync_should_not_override_existing_tool_names():
    provider = SimpleNamespace(id=uuid4(), tool_names=["Manual"])
    service, _ = _build_sync_service(provider=provider, tools=[{"name": "Click"}])

    service.sync_mcp_tools(provider.id)

    assert provider.tool_names == ["Manual"]


def test_sync_with_empty_tools_should_not_backfill():
    provider = SimpleNamespace(id=uuid4(), tool_names=[])
    service, _ = _build_sync_service(provider=provider, tools=[])

    result = service.sync_mcp_tools(provider.id)

    assert provider.tool_names == []
    assert result["status"] == "empty"


# --------------------------------------------------------------------------- #
#  _has_mcp_provider_table：元数据检查必须走同步引擎（async engine 不支持 inspect）
# --------------------------------------------------------------------------- #


def test_has_mcp_provider_table_should_inspect_sync_engine(monkeypatch):
    probed = []
    import internal.service.mcp_service as mcp_service_module

    class _Inspector:
        def has_table(self, name):
            probed.append(name)
            return True

    monkeypatch.setattr(mcp_service_module, "inspect", lambda engine: _Inspector())
    service = McpService(
        db=SimpleNamespace(sync_engine=object()),
        mcp_provider_manager=SimpleNamespace(),
        icon_generator_service=SimpleNamespace(),
    )

    assert service._has_mcp_provider_table() is True
    assert probed == ["mcp_provider"]


# --------------------------------------------------------------------------- #
#  get_binding_by_provider_key：仅有 provider_key 的调用方补全完整 binding
#  （工作流 MCP 节点等；2026-10-13 修复 headers 缺失导致的加载失败）
# --------------------------------------------------------------------------- #


def test_get_binding_by_provider_key_resolves_db_provider():
    provider = SimpleNamespace(
        name="demo", label="Demo", description="d", transport="streamable_http",
        url="https://x/mcp", command="",
        headers=[{"key": "Authorization", "value": "gAAAAA-encrypted"}],
        args=[], env={}, timeout_seconds=30, tool_names=["t"], tool_schema={},
        source_key="", source_type="custom",
    )
    db = SimpleNamespace(
        session=SimpleNamespace(
            query=lambda *_a, **_k: SimpleNamespace(
                filter=lambda *_a, **_k: SimpleNamespace(one_or_none=lambda: provider)
            )
        )
    )
    service = McpService(
        db=db, mcp_provider_manager=SimpleNamespace(), icon_generator_service=SimpleNamespace()
    )

    binding = service.get_binding_by_provider_key(f"db::{uuid4()}")

    assert binding is not None
    assert binding["url"] == "https://x/mcp"
    assert binding["headers"] == [{"key": "Authorization", "value": "gAAAAA-encrypted"}]
    assert binding["tool_names"] == ["t"]


def test_get_binding_by_provider_key_resolves_catalog_provider():
    entity = SimpleNamespace(
        name="cat", label="Cat", description="d", transport="sse", url="https://c/sse",
        command="", headers=[], args=[], env={}, timeout_seconds=30,
        tool_names=[], source_key="k", source_type="catalog",
    )
    manager = SimpleNamespace(
        get_provider=lambda name: SimpleNamespace(provider_entity=entity) if name == "cat" else None
    )
    service = McpService(
        db=SimpleNamespace(session=SimpleNamespace()),
        mcp_provider_manager=manager,
        icon_generator_service=SimpleNamespace(),
    )

    binding = service.get_binding_by_provider_key("cat")  # 非 uuid → catalog 形态

    assert binding is not None
    assert binding["url"] == "https://c/sse"
    assert binding["tool_schema"] == {}


def test_get_binding_by_provider_key_returns_none_for_unknown_key():
    manager = SimpleNamespace(get_provider=lambda name: None)
    service = McpService(
        db=SimpleNamespace(session=SimpleNamespace()),
        mcp_provider_manager=manager,
        icon_generator_service=SimpleNamespace(),
    )

    assert service.get_binding_by_provider_key("does-not-exist") is None
