"""多源目录适配器与生命周期配置的单测（不依赖外网 / DB）。

背景：容器当前只能访问国内站点（GitHub/Smithery/MCP Registry 均连接失败），
同步链路的真实抓取无法在本机复现，因此用 mock 覆盖归一化与分页契约；
失败可观测性（`tool_catalog_source_state.last_error`）由真实链路保证。
"""

from types import SimpleNamespace

import pytest

from internal.service.tool_catalog_service import (
    MODELSCOPE_SOURCE,
    MCP_REGISTRY_SOURCE,
    SMITHERY_SOURCE,
    McpRegistryAdapter,
    ModelScopeCatalogAdapter,
    SmitheryAdapter,
    ToolCatalogService,
)
from internal.service.tool_lifecycle_service import ToolLifecycleService


# ---------------------------------------------------------------------------
# 官方 Registry 归一化
# ---------------------------------------------------------------------------

def test_registry_adapter_skips_non_latest_and_inactive():
    adapter = McpRegistryAdapter()
    base = {
        "server": {
            "name": "acme/search",
            "title": "Search",
            "description": "search the web",
            "version": "1.0.0",
            "remotes": [{"type": "streamable-http", "url": "https://acme.example/mcp"}],
            "repository": {"url": "https://github.com/acme/search"},
        },
        "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True, "status": "active"}},
    }
    entry = adapter._normalize(base)
    assert entry is not None
    assert entry["source"] == MCP_REGISTRY_SOURCE
    assert entry["external_id"] == "acme/search"
    assert entry["transport_kind"] == "remote"
    assert entry["risk_hints"]["has_remote"] is True
    assert entry["risk_hints"]["has_package"] is False
    assert entry["publisher_verified"] is False  # 命名空间验证不等于安全审计

    not_latest = {
        "server": base["server"],
        "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": False, "status": "active"}},
    }
    assert adapter._normalize(not_latest) is None

    inactive = {
        "server": base["server"],
        "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True, "status": "deleted"}},
    }
    assert adapter._normalize(inactive) is None


def test_registry_adapter_marks_local_execution_and_credentials():
    adapter = McpRegistryAdapter()
    entry = adapter._normalize({
        "server": {
            "name": "acme/tool",
            "packages": [
                {
                    "runtimeHint": "npx",
                    "environmentVariables": [{"name": "API_KEY", "isRequired": True, "isSecret": True}],
                }
            ],
        },
        "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}},
    })
    assert entry is not None
    assert entry["transport_kind"] == "package"
    assert entry["risk_hints"]["local_execution"] is True
    assert entry["risk_hints"]["requires_credentials"] is True


def test_registry_adapter_requires_name():
    adapter = McpRegistryAdapter()
    assert adapter._normalize({"server": {}, "_meta": {}}) is None


# ---------------------------------------------------------------------------
# Smithery 归一化与分页
# ---------------------------------------------------------------------------

def test_smithery_adapter_marks_reference_only():
    adapter = SmitheryAdapter()
    entry = adapter._normalize({
        "qualifiedName": "brave",
        "displayName": "Brave Search",
        "description": "Search the web",
        "verified": True,
        "remote": True,
        "isDeployed": True,
        "unlisted": False,
        "inactive": False,
        "namespace": "brave",
        "useCount": 87579,
    })
    assert entry is not None
    assert entry["source"] == SMITHERY_SOURCE
    # 无直连 endpoint：必须标 reference_only，让规则引擎判 C 档
    assert entry["transport_kind"] == "reference"
    assert entry["risk_hints"]["reference_only"] is True
    assert entry["publisher_verified"] is True


def test_smithery_adapter_skips_inactive_and_unlisted():
    adapter = SmitheryAdapter()
    base = {"qualifiedName": "x", "displayName": "X"}
    assert adapter._normalize({**base, "inactive": True}) is None
    assert adapter._normalize({**base, "unlisted": True}) is None


def test_smithery_adapter_pagination(monkeypatch):
    adapter = SmitheryAdapter()

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {
                "servers": [{"qualifiedName": "a", "displayName": "A"}],
                "pagination": {"currentPage": 2, "totalPages": 3, "totalCount": 30},
            }

    monkeypatch.setattr(
        "internal.service.tool_catalog_service.requests.get",
        lambda *args, **kwargs: _Resp(),
    )
    entries, next_cursor = adapter.fetch_page(cursor="2", page_size=10)
    assert len(entries) == 1
    assert next_cursor == "3"


def test_smithery_adapter_stops_on_last_page(monkeypatch):
    adapter = SmitheryAdapter()

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {
                "servers": [{"qualifiedName": "b", "displayName": "B"}],
                "pagination": {"currentPage": 3, "totalPages": 3},
            }

    monkeypatch.setattr(
        "internal.service.tool_catalog_service.requests.get",
        lambda *args, **kwargs: _Resp(),
    )
    _, next_cursor = adapter.fetch_page(cursor="3", page_size=10)
    assert next_cursor == ""


# ---------------------------------------------------------------------------
# 源开关与生命周期配置
# ---------------------------------------------------------------------------

def test_enabled_sources_respects_admin_switches(monkeypatch):
    from internal.service import global_control_config_service as cfg_module

    monkeypatch.setattr(
        cfg_module.GlobalControlConfigService,
        "get_tool_catalog",
        classmethod(lambda cls: {"mcp_registry_enabled": True, "smithery_enabled": False}),
    )
    assert ToolCatalogService(session=object()).enabled_sources() == [MCP_REGISTRY_SOURCE]

    monkeypatch.setattr(
        cfg_module.GlobalControlConfigService,
        "get_tool_catalog",
        classmethod(lambda cls: {"mcp_registry_enabled": False, "smithery_enabled": True}),
    )
    assert ToolCatalogService(session=object()).enabled_sources() == [SMITHERY_SOURCE]

    monkeypatch.setattr(
        cfg_module.GlobalControlConfigService,
        "get_tool_catalog",
        classmethod(
            lambda cls: {
                "modelscope_enabled": True,
                "mcp_registry_enabled": False,
                "smithery_enabled": False,
            }
        ),
    )
    assert ToolCatalogService(session=object()).enabled_sources() == [MODELSCOPE_SOURCE]


# ---------------------------------------------------------------------------
# 魔搭目录适配器（MCP + Skills 空关键词分页同步）
# ---------------------------------------------------------------------------

def test_modelscope_adapter_merges_mcp_and_skills_and_paginates():
    adapter = ModelScopeCatalogAdapter()
    calls = []

    class _FakeSearch:
        def fetch_catalog_page(self, *, kind, query, page, page_size):
            calls.append((kind, query, page, page_size))
            if kind == "mcp":
                items = [{"source": "modelscope", "kind": "mcp", "external_id": f"m-{page}"}]
                return items, 150
            items = [{"source": "modelscope", "kind": "skill", "external_id": f"s-{page}"}]
            return items, 150

    adapter._search = _FakeSearch()
    entries, next_cursor = adapter.fetch_page(cursor="", page_size=100)
    assert calls == [("mcp", "", 1, 100), ("skill", "", 1, 100)]
    assert [e["external_id"] for e in entries] == ["m-1", "s-1"]
    assert next_cursor == "2"

    entries2, next_cursor2 = adapter.fetch_page(cursor="2", page_size=100)
    assert len(entries2) == 2
    # 2*100 >= total(150) → 两类都抓完，停止分页
    assert next_cursor2 == ""


def test_modelscope_adapter_stops_when_both_kinds_empty():
    adapter = ModelScopeCatalogAdapter()

    class _EmptySearch:
        def fetch_catalog_page(self, *, kind, query, page, page_size):
            return [], 0

    adapter._search = _EmptySearch()
    entries, next_cursor = adapter.fetch_page(cursor="3", page_size=50)
    assert entries == [] and next_cursor == ""


def test_sync_all_sources_sums_upserted_and_uses_enabled_modelscope(monkeypatch):
    from internal.service import global_control_config_service as cfg_module
    import internal.service.tool_catalog_service as catalog_module

    class _FakeAdapter:
        source = MODELSCOPE_SOURCE

        def fetch_page(self, *, cursor, page_size):
            return ([{"source": MODELSCOPE_SOURCE, "external_id": "x"}], "")

    monkeypatch.setattr(
        cfg_module.GlobalControlConfigService,
        "get_tool_catalog",
        classmethod(
            lambda cls: {
                "modelscope_enabled": True,
                "mcp_registry_enabled": False,
                "smithery_enabled": False,
                "sync_page_limit": 5,
            }
        ),
    )
    monkeypatch.setitem(catalog_module.ADAPTERS, MODELSCOPE_SOURCE, _FakeAdapter())
    service = ToolCatalogService(session=object())
    monkeypatch.setattr(service, "_upsert_entry", lambda entry: True)
    monkeypatch.setattr(service, "_save_state", lambda **kwargs: None)

    result = service.sync_all_sources(max_pages=1)
    assert result["sources"] == [MODELSCOPE_SOURCE]
    assert result["upserted"] == 1
    assert result["results"][0]["source"] == MODELSCOPE_SOURCE
    assert result["results"][0]["upserted"] == 1


def test_get_catalog_stats_only_reports_enabled_sources():
    """旧 mcp_registry 失败记录（如 20 天前的 kind 列报错）不应污染已启用源的同步状态。"""
    from types import SimpleNamespace

    class _StatsQuery:
        def __init__(self, result):
            self._result = result

        def scalar(self):
            return self._result

        def group_by(self, *_args, **_kwargs):
            return self

        def all(self):
            return self._result

    old_state = SimpleNamespace(
        source="mcp_registry",
        last_synced_at=None,
        last_error="Unconsumed column names: kind",
        item_count=0,
    )
    ms_state = SimpleNamespace(
        source=MODELSCOPE_SOURCE,
        last_synced_at=None,
        last_error="",
        item_count=7,
    )
    results = [
        _StatsQuery(7),                     # total
        _StatsQuery([("discovered", 7)]),   # status rows
        _StatsQuery([(MODELSCOPE_SOURCE, 7)]),  # source rows
        _StatsQuery([old_state, ms_state]), # source states
    ]

    class _Session:
        def query(self, *_args, **_kwargs):
            return results.pop(0)

    service = ToolCatalogService(session=_Session())
    service.enabled_sources = lambda: [MODELSCOPE_SOURCE]  # type: ignore[method-assign]
    stats = service.get_catalog_stats()
    assert stats["enabled_sources"] == [MODELSCOPE_SOURCE]
    assert [s["source"] for s in stats["sources"]] == [MODELSCOPE_SOURCE]
    assert stats["sources"][0]["item_count"] == 7
    assert stats["sources"][0]["last_error"] == ""


def test_lifecycle_settings_fall_back_to_defaults(monkeypatch):
    from internal.service import global_control_config_service as cfg_module

    monkeypatch.setattr(
        cfg_module.GlobalControlConfigService,
        "get_tool_lifecycle",
        classmethod(lambda cls: {**_default_lifecycle(), "idle_retire_days": 120}),
    )
    cfg = ToolLifecycleService(session=object()).settings()
    assert cfg["idle_retire_days"] == 120
    assert cfg["max_probe_failures"] == 3


def test_lifecycle_sweep_is_skippable_and_dry_run_by_config(monkeypatch):
    from internal.service import global_control_config_service as cfg_module

    service = ToolLifecycleService(session=_SessionStub())
    monkeypatch.setattr(
        cfg_module.GlobalControlConfigService,
        "get_tool_lifecycle",
        classmethod(lambda cls: {**_default_lifecycle(), "enabled": False}),
    )
    assert service.sweep() == {"skipped": "disabled_by_admin", "dry_run": False}

    # 关掉 enabled 但显式 dry_run 仍允许观察
    result = service.sweep(dry_run=True)
    assert result["dry_run"] is True
    assert "catalog_stale" in result


class _QueryStub:
    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def all(self):
        return []

    def first(self):
        return None

    def count(self):
        return 0


class _SessionStub:
    def query(self, *_args, **_kwargs):
        return _QueryStub()

    def commit(self):
        pass


def _default_lifecycle() -> dict:
    return {
        "enabled": True,
        "catalog_stale_days": 30,
        "max_probe_failures": 3,
        "idle_warn_days": 30,
        "idle_retire_days": 90,
        "min_success_sample": 20,
        "min_success_rate": 0.6,
        "usage_warmup_days": 14,
        "sweep_dry_run": False,
    }
