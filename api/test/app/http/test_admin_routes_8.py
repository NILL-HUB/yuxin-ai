"""Admin 管理端点 Quart 异步端点（app.http.admin_routes_8）单元测试。

批次 8 覆盖：prompt_template / builtin_tool / public_ai_feature /
routing_log / resource_entry / recycle_bin /
cost_stats / orchestration_flag / audit_log / orchestration_release /
upload_file。
"""
import asyncio
import io
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from werkzeug.datastructures import FileStorage

import app.http.asgi_app as asgi_app
from app.http import support
import app.http.admin_routes_8 as admin_routes_8
from app.http.admin_routes_8 import register_routes

register_routes(asgi_app.quart_app)


@dataclass
class _Paginator:
    total_page: int = 1
    total_record: int = 1
    current_page: int = 1
    page_size: int = 20


def _mock_resolve_account(monkeypatch, account):
    """模拟已认证用户：替换 support._resolve_account 直接返回该账号（C-1 加固后测试模拟登录的方式）。"""

    async def _fake_resolve_account(account_id_override=None):
        return account, None

    monkeypatch.setattr(support, "_resolve_account", _fake_resolve_account)
    return account


def _setup(monkeypatch, services):
    account = SimpleNamespace(id=uuid4())
    admin_id = uuid4()

    async def _resolve_admin_permission(permission_code):
        return {
            "id": str(admin_id),
            "permissions": [
                "orchestration_flag:read",
                "orchestration_flag:update",
            ],
        }, None

    monkeypatch.setattr(support, "_load_account", lambda _aid: account)
    monkeypatch.setattr(support, "_get_service", lambda cls: services.get(cls))
    monkeypatch.setattr(
        support,
        "_resolve_admin_permission",
        _resolve_admin_permission,
    )
    _mock_resolve_account(monkeypatch, account)
    return account


def _prompt_detail(prompt_key):
    return {
        "prompt_key": prompt_key,
        "name": "Prompt 模板",
        "category": "general",
        "description": "desc",
        "content": "hello {name}",
        "variables": {"name": {"description": "name"}},
        "source": "system",
        "source_path": "prompts/general.yaml",
        "content_hash": "hash",
        "enabled": True,
        "version": 1,
        "updated_at": 1710000000,
        "created_at": 1710000000,
    }


def _builtin_tool_dict(tool_id):
    return {
        "id": str(tool_id),
        "provider_id": str(uuid4()),
        "name": "web_search",
        "label": "Web Search",
        "description": "desc",
        "params": [],
        "task_keywords": ["search"],
        "python_module": "web_search",
        "source": "builtin",
        "enabled": True,
        "updated_at": 1710000000,
        "created_at": 1710000000,
        "provider": {
            "id": str(uuid4()),
            "name": "web",
            "label": "Web",
            "description": "",
            "icon": "",
            "background": "",
            "category": "general",
        },
    }


def _feature_record(feature_key):
    return SimpleNamespace(
        feature_key=feature_key,
        feature_name="路由",
        feature_category="routing",
        feature_description="desc",
        model_config_id=str(uuid4()),
        enabled=True,
        fallback_tier="1",
        model_type="llm",
        billable=True,
        deprecated=False,
        last_called_at=None,
        extra_config={},
        updated_at=datetime(2026, 8, 8, 8, 0, 0),
        created_at=datetime(2026, 8, 8, 8, 0, 0),
    )


def _routing_log_dict():
    return {
        "id": str(uuid4()),
        "account_id": str(uuid4()),
        "message_id": str(uuid4()),
        "routing_decision": {},
        "agent_candidates": [],
        "filtered_out_agents": [],
        "tool_candidates": [],
        "filtered_out_tools": [],
        "knowledge_hits": [],
        "billing_events": [],
        "invoke_from": "app",
        "user_query": "hello",
        "task_classification": {},
        "model_selection": {},
        "agent_pool_hits": [],
        "tool_pool_hits": [],
        "key_usage": {},
        "cost_summary": {},
        "latency_ms": 100,
        "fallback_reason": "",
        "redaction_enabled": False,
        "retention_expires_at": None,
        "status": "success",
        "created_at": 1710000000,
    }


def _mcp_provider_dict():
    return {
        "id": str(uuid4()),
        "provider_key": "fake",
        "name": "fake",
        "label": "Fake",
        "icon": "",
        "background": "",
        "description": "",
        "category": "general",
        "transport": "http",
        "url": "http://localhost",
        "command": "",
        "timeout_seconds": 30,
        "source_type": "custom",
    }


def _skill_package_dict():
    return {
        "id": str(uuid4()),
        "source_key": "skill-key",
        "source_path": "skills/xxx",
        "name": "skill",
        "label": "Skill",
        "description": "",
        "category": "general",
        "tags": [],
        "executor_type": "scf",
    }


def _recycle_item(item_id):
    return SimpleNamespace(
        id=item_id,
        resource_type="knowledge_base",
        resource_id=str(uuid4()),
        resource_key="kb-key",
        resource_name="知识库",
        deleted_by=str(uuid4()),
        deleted_by_name="管理员",
        deleted_by_type="admin",
        deleted_at=datetime(2026, 8, 8, 8, 0, 0),
        retention_days=7,
        expire_at=datetime(2026, 8, 15, 8, 0, 0),
        status="pending",
        remark="",
        snapshot={},
    )


class _FakePromptSyncService:
    def __init__(self):
        self.calls = []

    def list_prompts(self, category=None):
        self.calls.append(("list", category))
        return [_prompt_detail("pt_optimizer")]

    def get_prompt_detail(self, prompt_key):
        self.calls.append(("get", prompt_key))
        if prompt_key == "pt_missing":
            return None
        return _prompt_detail(prompt_key)

    def update_prompt(self, prompt_key, *, content=None, description=None, enabled=None):
        self.calls.append(("update", prompt_key, content, description, enabled))
        return _prompt_detail(prompt_key)

    def reset_prompt(self, prompt_key):
        self.calls.append(("reset", prompt_key))
        return _prompt_detail(prompt_key)


class _FakeSystemPromptLibraryService:
    def __init__(self):
        self.calls = []

    def load_yaml_prompts(self):
        self.calls.append(("yaml",))
        return {"pt_optimizer": "system", "pt_review": "system"}

    def list_managed_prompts(self, category=None):
        self.calls.append(("managed_list", category))
        return [_prompt_detail("pt_optimizer")]

    def get_managed_prompt_detail(self, prompt_key):
        self.calls.append(("managed_get", prompt_key))
        return _prompt_detail(prompt_key)

    def update_managed_prompt(self, prompt_key, *, content=None, description=None, enabled=None):
        self.calls.append(("managed_update", prompt_key, content, description, enabled))
        return _prompt_detail(prompt_key)

    def reset_managed_prompt(self, prompt_key):
        self.calls.append(("managed_reset", prompt_key))
        return _prompt_detail(prompt_key)

    def delete_managed_prompt(self, prompt_key, *, deleted_by=None, retention_days=None):
        self.calls.append(("managed_delete", prompt_key, deleted_by, retention_days))
        return True


class _FakeBuiltinToolService:
    def __init__(self):
        self.calls = []

    def get_builtin_tools(self):
        self.calls.append(("tools",))
        return [_builtin_tool_dict(uuid4())]

    def get_categories(self):
        self.calls.append(("categories",))
        return [{"name": "general", "label": "通用"}]


class _FakePublicAIFeatureService:
    def __init__(self):
        self.calls = []

    def list_all_features(self):
        self.calls.append(("list",))
        return [_feature_record("feature_routing"), _feature_record("feature_memory")]

    def list_tool_billing_switches(self):
        self.calls.append(("list_tool_billing_switches",))
        record = _feature_record("api_tool")
        record.feature_category = "tool"
        record.model_type = "billing"
        record.model_config_id = None
        return [record]

    def get_feature_config(self, feature_key):
        self.calls.append(("get", feature_key))
        if feature_key == "feature_missing":
            return None
        return _feature_record(feature_key)


class _FakeRoutingLogService:
    def __init__(self):
        self.calls = []

    def page(self, **kwargs):
        self.calls.append(("page", kwargs))
        return {
            "list": [_routing_log_dict()],
            "paginator": {
                "total_record": 1,
                "total_page": 1,
                "current_page": kwargs.get("page", 1),
                "page_size": kwargs.get("page_size", 20),
            },
            "summary": {"total_cost": "0.1", "success_rate": "1.0"},
        }

    def detail(self, log_id):
        self.calls.append(("detail", log_id))
        if str(log_id) == "00000000-0000-0000-0000-000000000000":
            return None
        return _routing_log_dict()

    def distribution(self, *, start_at=None, end_at=None, dimension="execution_mode", limit=20):
        self.calls.append(("distribution", dimension, start_at, end_at, limit))
        if dimension == "bogus":
            raise ValueError("不支持的维度: bogus")
        return {"dimension": dimension, "items": [], "total_count": 0}


class _FakeRoutingLogRetentionService:
    def __init__(self):
        self.calls = []

    def describe(self):
        self.calls.append(("describe",))
        return {
            "retention_days": 7,
            "redaction_enabled": False,
            "default_retention_days": 7,
            "min_retention_days": 1,
            "max_retention_days": 3650,
            "code": "routing_log",
        }

    def set_settings(self, *, retention_days, redaction_enabled, admin_user_id=None):
        self.calls.append(("set", retention_days, redaction_enabled, admin_user_id))
        return {
            "retention_days": retention_days,
            "redaction_enabled": redaction_enabled,
            "default_retention_days": 7,
            "min_retention_days": 1,
            "max_retention_days": 3650,
            "code": "routing_log",
        }


class _FakeAdminToolGovernanceService:
    def __init__(self):
        self.calls = []

    def list_policies(self, *, source_type, current_page=1, page_size=20, keyword=""):
        self.calls.append(("policies", source_type, current_page, page_size, keyword))
        return {
            "list": [{"id": str(uuid4()), "name": "web_search"}],
            "paginator": {
                "total_record": 1,
                "total_page": 1,
                "current_page": current_page,
                "page_size": page_size,
            },
        }


class _FakeMcpService:
    def __init__(self):
        self.calls = []

    def get_admin_mcp_providers_with_page(self, req):
        self.calls.append(("mcp", req.current_page.data, req.page_size.data, req.search_word.data))
        return [_mcp_provider_dict()], _Paginator()


class _FakeSkillService:
    def __init__(self):
        self.calls = []

    def get_skill_packages_with_page(self, req):
        self.calls.append(("skills", req.current_page.data, req.page_size.data, req.category.data))
        return [_skill_package_dict()], _Paginator()


class _FakeRecycleBinService:
    def __init__(self):
        self.calls = []

    def list_items(self, **kwargs):
        self.calls.append(("list", kwargs))
        return {
            "items": [_recycle_item(1)],
            "total": 1,
            "page": kwargs.get("page", 1),
            "page_size": kwargs.get("page_size", 20),
            "total_pages": 1,
            "total_record": 1,
        }

    def get_item(self, item_id):
        self.calls.append(("get", item_id))
        return _recycle_item(item_id)

    def restore_item(self, item_id, *, admin_user_id=None):
        self.calls.append(("restore", item_id, admin_user_id))
        return _recycle_item(item_id)

    def purge_admin_item(self, item_id, *, admin_user_id=None):
        self.calls.append(("purge", item_id, admin_user_id))
        return {
            "id": item_id,
            "resource_type": "knowledge_base",
            "resource_name": "用户知识库",
            "released_bytes": 456,
        }


class _FakeCostStatsService:
    def __init__(self):
        self.calls = []

    def overview(self, *, start_at=None, end_at=None):
        self.calls.append(("overview", start_at, end_at))
        return {
            "total_credits": 100,
            "total_requests": 10,
            "avg_cost_per_request": 10.0,
            "total_input_tokens": 1000,
            "total_output_tokens": 500,
        }

    def by_dimension(self, *, dimension="user", start_at=None, end_at=None, limit=10):
        self.calls.append(("by_dimension", dimension, start_at, end_at, limit))
        return {
            "dimension": dimension,
            "items": [{"name": "u1", "total_credits": 50, "request_count": 5, "avg_credits": 10.0, "percentage": 50.0}],
            "total_credits": 50,
        }

    def timeseries(self, *, granularity="day", start_at=None, end_at=None, tz_offset_minutes=0):
        self.calls.append(("timeseries", granularity, start_at, end_at, tz_offset_minutes))
        return {
            "granularity": granularity,
            "points": [{"timestamp": 1710000000, "total_credits": 10, "request_count": 2}],
        }


class _FakeOrchestrationFeatureFlagService:
    def __init__(self):
        self.calls = []

    def list_flags(self):
        self.calls.append(("list",))
        return [
            {
                "code": "flag_enable_xxx",
                "name": "功能开关",
                "description": "desc",
                "enabled": True,
                "risk_level": "low",
                "fallback_behavior": "off",
                "updated_by": str(uuid4()),
            }
        ]

    def update_flag(self, *, code, enabled=False, operator_id=None):
        self.calls.append(("update", code, enabled, operator_id))
        return {
            "code": code,
            "name": "功能开关",
            "description": "desc",
            "enabled": enabled,
            "risk_level": "low",
            "fallback_behavior": "off",
            "updated_by": str(operator_id),
        }


class _StatefulAuthFlagService(_FakeOrchestrationFeatureFlagService):
    def __init__(self):
        super().__init__()
        self.state = {
            "AUTH_EMAIL_ENABLED": False,
            "AUTH_PHONE_ENABLED": False,
            "AUTH_LOGIN_CHALLENGE_ENABLED": False,
        }

    def list_flags(self):
        self.calls.append(("list",))
        return [
            {
                "code": code,
                "name": code,
                "description": "desc",
                "enabled": enabled,
                "risk_level": "low",
                "fallback_behavior": "off",
                "updated_by": str(uuid4()),
            }
            for code, enabled in self.state.items()
        ]

    def update_flag(self, *, code, enabled=False, operator_id=None):
        self.calls.append(("update", code, enabled, operator_id))
        self.state[code] = enabled
        return {
            "code": code,
            "name": code,
            "description": "desc",
            "enabled": enabled,
            "risk_level": "low",
            "fallback_behavior": "off",
            "updated_by": str(operator_id),
        }


class _FakeAuditLogService:
    def __init__(self):
        self.calls = []

    def list_audit_logs(self, **kwargs):
        self.calls.append(("list", kwargs))
        return {
            "list": [
                {
                    "id": str(uuid4()),
                    "admin_user_id": str(uuid4()),
                    "admin_user_name": "管理员",
                    "account_id": None,
                    "account_name": None,
                    "action": kwargs.get("action", ""),
                    "resource_type": kwargs.get("resource_type", ""),
                    "resource_id": str(uuid4()),
                    "ip": "127.0.0.1",
                    "user_agent": "pytest",
                    "before_data": {},
                    "after_data": {},
                    "created_at": 1710000000,
                }
            ],
            "paginator": {
                "total_record": 1,
                "total_page": 1,
                "current_page": kwargs.get("current_page", 1),
                "page_size": kwargs.get("page_size", 20),
            },
        }


class _FakeOrchestrationReleaseCheckService:
    def __init__(self):
        self.calls = []

    def build_report(self):
        self.calls.append(("build",))
        return {
            "test_status": {"passed": True},
            "migration_status": {"pending": []},
            "feature_flags": [{"code": "flag_1", "enabled": True}],
            "security_checklist": {"ok": True},
            "cost_metrics": {"total_credits": 100},
            "routing_metrics": {"success_rate": 1.0},
            "rollback_plan": {"steps": []},
            "warnings": [],
        }


class _FakeCosService:
    def __init__(self):
        self.calls = []

    def upload_file(self, file, only_image=True, account=None):
        self.calls.append(("upload", file.filename, only_image))
        return SimpleNamespace(key="path/key.png")

    def get_file_url(self, key, download_name=None):
        self.calls.append(("url", key))
        return "https://cdn.example/key.png"


class TestAdminRoutes8Registered:
    def test_routes_registered(self):
        rules = [r.rule for r in asgi_app.quart_app.url_map.iter_rules()]
        assert "/admin/prompt-templates" in rules
        assert "/admin/builtin-tools" in rules
        assert "/admin/public-ai-features/models" in rules
        assert "/admin/routing-logs/retention" in rules
        assert "/admin/recycle-bin" in rules
        assert "/admin/cost-stats/overview" in rules
        assert "/admin/orchestration-flags" in rules
        assert "/admin/audit-logs" in rules
        assert "/admin/orchestration-release-check" in rules
        assert "/admin/upload-files/image" in rules
        assert "/admin/mail-config" in rules
        assert "/admin/mail-config/test" in rules
        assert "/admin/sms-config" in rules
        assert "/admin/sms-config/test" in rules

    def test_register_routes_idempotent(self):
        admin_routes_8.register_routes(asgi_app.quart_app)
        assert admin_routes_8._registered is True


class TestAdminPromptTemplate:
    def _setup(self, monkeypatch):
        from internal.service.prompt_sync_service import PromptSyncService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        sync_svc = _FakePromptSyncService()
        library_svc = _FakeSystemPromptLibraryService()
        _setup(
            monkeypatch,
            {PromptSyncService: sync_svc, SystemPromptLibraryService: library_svc},
        )
        return sync_svc, library_svc

    def test_list(self, monkeypatch):
        sync_svc, library_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/prompt-templates?account_id={uuid4()}&category=general")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert len(payload["data"]["items"]) == 2
        assert sync_svc.calls[0][0] == "list"
        assert library_svc.calls[0][0] == "managed_list"

    def test_get_system_prompt(self, monkeypatch):
        _, library_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/prompt-templates/pt_optimizer?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["prompt_key"] == "pt_optimizer"
        assert library_svc.calls[0][0] == "yaml"
        assert library_svc.calls[1][0] == "managed_get"

    def test_get_prompt_not_found(self, monkeypatch):
        sync_svc, _ = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/prompt-templates/pt_missing?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 404
        assert payload["code"] == "not_found"
        assert sync_svc.calls[0] == ("get", "pt_missing")

    def test_update(self, monkeypatch):
        sync_svc, _ = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.patch(
                    f"/admin/prompt-templates/pt_unknown?account_id={uuid4()}",
                    json={"content": "new", "enabled": True},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["prompt_key"] == "pt_unknown"
        assert sync_svc.calls[0] == ("update", "pt_unknown", "new", None, True)

    def test_update_system_prompt(self, monkeypatch):
        _, library_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.patch(
                    f"/admin/prompt-templates/pt_optimizer?account_id={uuid4()}",
                    json={"content": "new"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert library_svc.calls[1][0] == "managed_update"
        assert library_svc.calls[1][1] == "pt_optimizer"
        assert library_svc.calls[1][2] == "new"

    def test_reset(self, monkeypatch):
        _, library_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(f"/admin/prompt-templates/pt_optimizer/reset?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["prompt_key"] == "pt_optimizer"
        assert library_svc.calls[1][0] == "managed_reset"

    def test_delete_system_prompt(self, monkeypatch):
        _, library_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.delete(
                    f"/admin/prompt-templates/pt_optimizer?account_id={uuid4()}",
                    json={"retention_days": 30},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["prompt_key"] == "pt_optimizer"
        assert library_svc.calls[1][0] == "managed_delete"
        assert library_svc.calls[1][3] == 30

    def test_delete_non_system_prompt(self, monkeypatch):
        _, library_svc = self._setup(monkeypatch)
        monkeypatch.setattr(library_svc.__class__, "load_yaml_prompts", lambda self: {})

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.delete(f"/admin/prompt-templates/pt_optimizer?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"


class TestAdminBuiltinTool:
    def _setup(self, monkeypatch):
        from internal.service import BuiltinToolService

        svc = _FakeBuiltinToolService()
        _setup(monkeypatch, {BuiltinToolService: svc})
        return svc

    def test_list(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/builtin-tools?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]) == 1
        assert svc.calls[0] == ("tools",)

    def test_categories(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/builtin-tools/categories?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"][0]["name"] == "general"
        assert svc.calls[0] == ("categories",)

    def test_get_tool(self, monkeypatch):
        self._setup(monkeypatch)
        tool_id = uuid4()
        monkeypatch.setattr(admin_routes_8, "_builtin_tool_detail", lambda tid: _builtin_tool_dict(tid))

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/builtin-tools/{tool_id}?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["name"] == "web_search"

    def test_update_tool(self, monkeypatch):
        self._setup(monkeypatch)
        tool_id = uuid4()
        monkeypatch.setattr(admin_routes_8, "_builtin_tool_update", lambda tid, data: _builtin_tool_dict(tid))

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.patch(
                    f"/admin/builtin-tools/{tool_id}?account_id={uuid4()}",
                    json={"label": "New Label"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["id"] == str(tool_id)


class TestAdminPublicAIFeature:
    def _setup(self, monkeypatch):
        from internal.service.public_ai_feature_service import PublicAIFeatureService

        svc = _FakePublicAIFeatureService()
        _setup(monkeypatch, {PublicAIFeatureService: svc})
        return svc

    def test_list(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/public-ai-features?account_id={uuid4()}&enabled=true&category=routing"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["total"] == 2
        assert payload["data"]["items"][0]["feature_key"] == "feature_routing"
        assert svc.calls[0] == ("list",)

    def test_list_tool_billing_switches(self, monkeypatch):
        """工具计费开关有独立读取入口，供工具管理页使用。"""
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/tool-billing-switches?account_id={uuid4()}"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["total"] == 1
        assert payload["data"]["items"][0]["feature_key"] == "api_tool"
        assert svc.calls[0] == ("list_tool_billing_switches",)

    def test_models(self, monkeypatch):
        self._setup(monkeypatch)
        monkeypatch.setattr(
            admin_routes_8,
            "_list_available_models",
            lambda model_type: [{"id": str(uuid4()), "label": "llm / gpt", "model_type": model_type}],
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/public-ai-features/models?account_id={uuid4()}&model_type=llm"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]["items"]) == 1

    def test_get_feature(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/public-ai-features/feature_routing?account_id={uuid4()}"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["feature_key"] == "feature_routing"
        assert svc.calls[0] == ("get", "feature_routing")

    def test_get_feature_not_found(self, monkeypatch):
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/public-ai-features/feature_missing?account_id={uuid4()}"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 404
        assert payload["code"] == "not_found"

    def test_update_feature(self, monkeypatch):
        self._setup(monkeypatch)
        monkeypatch.setattr(
            admin_routes_8,
            "_update_public_ai_feature",
            lambda key, payload: _feature_record(key),
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.patch(
                    f"/admin/public-ai-features/feature_routing?account_id={uuid4()}",
                    json={"enabled": False, "billable": True},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["feature_key"] == "feature_routing"

    def test_update_feature_merges_extra_config(self, monkeypatch):
        """_update_public_ai_feature 合并透传 extra_config：新增键生效、未传入键保留。"""
        from contextlib import contextmanager
        from internal.extension import database_extension
        from internal.lib import runtime_context

        record = SimpleNamespace(
            model_config_id=None,
            enabled=True,
            fallback_tier="2",
            billable=False,
            extra_config={"keep": 1, "max_bytes_fallback": 1073741824},
        )
        query = SimpleNamespace(
            filter_by=lambda **kwargs: SimpleNamespace(first=lambda: record)
        )
        fake_db = SimpleNamespace(
            session=SimpleNamespace(
                query=lambda cls: query,
                commit=lambda: None,
                refresh=lambda r: None,
            )
        )

        @contextmanager
        def _scope():
            yield

        monkeypatch.setattr(runtime_context, "app_session_scope", _scope)
        monkeypatch.setattr(database_extension, "db", fake_db)

        result = admin_routes_8._update_public_ai_feature(
            "media_fetch",
            {"enabled": False, "extra_config": {"max_bytes_fallback": 268435456}},
        )
        assert result.enabled is False
        assert result.extra_config == {
            "keep": 1,
            "max_bytes_fallback": 268435456,
        }

    def test_update_feature_ignores_non_dict_extra_config(self, monkeypatch):
        """extra_config 非 dict（如字符串）时应被忽略，不破坏既有配置。"""
        from contextlib import contextmanager
        from internal.extension import database_extension
        from internal.lib import runtime_context

        record = SimpleNamespace(
            model_config_id=None,
            enabled=True,
            fallback_tier="2",
            billable=False,
            extra_config={"max_bytes_fallback": 1073741824},
        )
        query = SimpleNamespace(
            filter_by=lambda **kwargs: SimpleNamespace(first=lambda: record)
        )
        fake_db = SimpleNamespace(
            session=SimpleNamespace(
                query=lambda cls: query,
                commit=lambda: None,
                refresh=lambda r: None,
            )
        )

        @contextmanager
        def _scope():
            yield

        monkeypatch.setattr(runtime_context, "app_session_scope", _scope)
        monkeypatch.setattr(database_extension, "db", fake_db)

        result = admin_routes_8._update_public_ai_feature(
            "media_fetch",
            {"enabled": True, "extra_config": "not-a-dict"},
        )
        assert result.extra_config == {"max_bytes_fallback": 1073741824}

    def test_update_tool_billing_switch_rejects_model_binding(self, monkeypatch):
        """工具计费开关不是 AI 功能：拒绝绑定模型/回退档位。"""
        from contextlib import contextmanager
        from internal.exception import ValidateErrorException
        from internal.extension import database_extension
        from internal.lib import runtime_context

        record = SimpleNamespace(
            feature_category="tool",
            model_config_id=None,
            enabled=True,
            fallback_tier="1",
            billable=True,
            extra_config={},
        )
        query = SimpleNamespace(
            filter_by=lambda **kwargs: SimpleNamespace(first=lambda: record)
        )
        fake_db = SimpleNamespace(
            session=SimpleNamespace(
                query=lambda cls: query,
                commit=lambda: None,
                refresh=lambda r: None,
            )
        )

        @contextmanager
        def _scope():
            yield

        monkeypatch.setattr(runtime_context, "app_session_scope", _scope)
        monkeypatch.setattr(database_extension, "db", fake_db)

        with pytest.raises(ValidateErrorException):
            admin_routes_8._update_public_ai_feature(
                "api_tool", {"model_config_id": str(uuid4())}
            )
        with pytest.raises(ValidateErrorException):
            admin_routes_8._update_public_ai_feature(
                "api_tool", {"fallback_tier": "3"}
            )

    def test_update_tool_billing_switch_only_writes_billable_and_clears_cache(
        self, monkeypatch
    ):
        """只允许改 billable；写入后清 feature_billable 缓存，立即生效。"""
        from contextlib import contextmanager
        from internal.extension import database_extension
        from internal.lib import runtime_context
        from internal.service import resource_billing_service

        record = SimpleNamespace(
            feature_category="tool",
            model_config_id="stale-model-id",
            enabled=False,
            fallback_tier="1",
            billable=True,
            extra_config={},
        )
        query = SimpleNamespace(
            filter_by=lambda **kwargs: SimpleNamespace(first=lambda: record)
        )
        fake_db = SimpleNamespace(
            session=SimpleNamespace(
                query=lambda cls: query,
                commit=lambda: None,
                refresh=lambda r: None,
            )
        )
        cleared = []
        monkeypatch.setattr(
            resource_billing_service,
            "clear_feature_billable_cache",
            lambda: cleared.append(True),
        )

        @contextmanager
        def _scope():
            yield

        monkeypatch.setattr(runtime_context, "app_session_scope", _scope)
        monkeypatch.setattr(database_extension, "db", fake_db)

        result = admin_routes_8._update_public_ai_feature(
            "api_tool", {"billable": False}
        )
        assert result.billable is False
        assert result.model_config_id is None
        # 只改 billable 不得顺手重新启用记录
        assert result.enabled is False
        assert cleared == [True]

    def _patch_public_ai_db(self, monkeypatch, record, model):
        """把 _update_public_ai_feature 的 DB 依赖替换为按模型类分派的内存实现。"""
        from contextlib import contextmanager
        from internal.extension import database_extension
        from internal.lib import runtime_context
        from internal.model.resource_pool_entity import ResourcePoolConfig

        class _Query:
            def __init__(self, target):
                self._target = target

            def filter_by(self, **kwargs):
                return self

            def first(self):
                return model if self._target is ResourcePoolConfig else record

        fake_db = SimpleNamespace(
            session=SimpleNamespace(
                query=lambda target: _Query(target),
                commit=lambda: None,
                refresh=lambda r: None,
            )
        )

        @contextmanager
        def _scope():
            yield

        monkeypatch.setattr(runtime_context, "app_session_scope", _scope)
        monkeypatch.setattr(database_extension, "db", fake_db)

    def _feature_record(self):
        return SimpleNamespace(
            feature_key="feature_routing",
            model_config_id=None,
            enabled=True,
            fallback_tier="2",
            billable=False,
            extra_config={},
        )

    def test_update_feature_rejects_disabled_model(self, monkeypatch):
        """绑定 disabled 模型：字段级 400，且记录不被修改。"""
        from internal.exception import ValidateErrorException

        model_id = uuid4()
        record = self._feature_record()
        model = SimpleNamespace(
            id=model_id, status="disabled", provider="p", model_name="m"
        )
        self._patch_public_ai_db(monkeypatch, record, model)

        with pytest.raises(ValidateErrorException) as exc_info:
            admin_routes_8._update_public_ai_feature(
                "feature_routing", {"model_config_id": str(model_id)}
            )

        assert exc_info.value.data["model_config_id"]
        assert "未启用" in str(exc_info.value)
        assert record.model_config_id is None

    def test_update_feature_rejects_missing_model(self, monkeypatch):
        from internal.exception import ValidateErrorException

        record = self._feature_record()
        self._patch_public_ai_db(monkeypatch, record, None)

        with pytest.raises(ValidateErrorException) as exc_info:
            admin_routes_8._update_public_ai_feature(
                "feature_routing", {"model_config_id": str(uuid4())}
            )

        assert exc_info.value.data["model_config_id"]
        assert record.model_config_id is None

    def test_update_feature_rejects_malformed_model_id(self, monkeypatch):
        from internal.exception import ValidateErrorException

        record = self._feature_record()
        self._patch_public_ai_db(monkeypatch, record, None)

        with pytest.raises(ValidateErrorException) as exc_info:
            admin_routes_8._update_public_ai_feature(
                "feature_routing", {"model_config_id": "not-a-uuid"}
            )

        assert exc_info.value.data["model_config_id"]
        assert record.model_config_id is None

    def test_update_feature_accepts_active_model(self, monkeypatch):
        model_id = uuid4()
        record = self._feature_record()
        model = SimpleNamespace(
            id=model_id, status="active", provider="p", model_name="m"
        )
        self._patch_public_ai_db(monkeypatch, record, model)

        result = admin_routes_8._update_public_ai_feature(
            "feature_routing", {"model_config_id": str(model_id)}
        )

        assert result.model_config_id == str(model_id)

    def test_update_feature_allows_unbind(self, monkeypatch):
        record = self._feature_record()
        record.model_config_id = str(uuid4())
        self._patch_public_ai_db(monkeypatch, record, None)

        result = admin_routes_8._update_public_ai_feature(
            "feature_routing", {"model_config_id": None}
        )

        assert result.model_config_id is None

    def test_update_feature_disabled_model_route_returns_field_level_400(self, monkeypatch):
        """路由层把 ValidateErrorException 映射为 validate_error + 字段级 data。"""
        from internal.exception import ValidateErrorException

        self._setup(monkeypatch)

        def _raise(key, payload):
            raise ValidateErrorException(
                "模型未启用", data={"model_config_id": ["模型未启用"]}
            )

        monkeypatch.setattr(admin_routes_8, "_update_public_ai_feature", _raise)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.patch(
                    f"/admin/public-ai-features/feature_routing?account_id={uuid4()}",
                    json={"model_config_id": str(uuid4())},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"
        assert payload["data"]["model_config_id"] == ["模型未启用"]

    def test_batch_bind_preview(self, monkeypatch):
        """批量绑定预览：调用模块 helper 并返回受影响功能清单。"""
        self._setup(monkeypatch)
        captured = {}
        expected_model = {"id": str(uuid4()), "provider": "deepseek", "model_name": "deepseek-chat", "model_type": "chat", "tier": "2"}
        expected_items = [
            {
                "feature_key": "feature_routing",
                "feature_name": "路由",
                "feature_category": "routing",
                "model_type": "chat",
                "model_config_id": str(uuid4()),
                "fallback_tier": "2",
                "enabled": True,
            }
        ]
        monkeypatch.setattr(
            admin_routes_8,
            "_preview_batch_bind_feature_model",
            lambda model_type, model_config_id: (
                captured.update(model_type=model_type, model_config_id=model_config_id)
                or {"updated": 1, "skipped": 0, "items": expected_items, "model": expected_model}
            ),
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    "/admin/public-ai-features/batch-bind/preview?account_id={}".format(uuid4()),
                    json={"model_type": "chat", "model_config_id": expected_model["id"]},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["updated"] == 1
        assert payload["data"]["model"]["model_type"] == "chat"
        assert captured["model_type"] == "chat"
        assert captured["model_config_id"] == expected_model["id"]

    def test_batch_bind(self, monkeypatch):
        """批量绑定：调用模块 helper 并返回执行统计。"""
        self._setup(monkeypatch)
        captured = {}
        model_id = str(uuid4())
        expected_items = [
            {
                "feature_key": "feature_routing",
                "feature_name": "路由",
                "feature_category": "routing",
                "model_type": "chat",
                "model_config_id": model_id,
                "fallback_tier": "2",
                "enabled": True,
            }
        ]
        monkeypatch.setattr(
            admin_routes_8,
            "_batch_bind_feature_model",
            lambda model_type, model_config_id, fallback_tier: (
                captured.update(model_type=model_type, model_config_id=model_config_id, fallback_tier=fallback_tier)
                or {
                    "updated": 1,
                    "skipped": 0,
                    "items": expected_items,
                    "model": {"id": model_id, "provider": "deepseek", "model_name": "deepseek-chat", "model_type": "chat", "tier": "2"},
                }
            ),
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    "/admin/public-ai-features/batch-bind?account_id={}".format(uuid4()),
                    json={"model_type": "chat", "model_config_id": model_id, "fallback_tier": "2"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["updated"] == 1
        assert captured["model_type"] == "chat"
        assert captured["model_config_id"] == model_id
        assert captured["fallback_tier"] == "2"

    def test_batch_bind_missing_model_id(self, monkeypatch):
        """缺少 model_config_id 时返回参数错误。"""
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    "/admin/public-ai-features/batch-bind?account_id={}".format(uuid4()),
                    json={"model_type": "chat"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"

    def test_batch_bind_model_not_found(self, monkeypatch):
        """目标模型不存在时返回 400。"""
        self._setup(monkeypatch)

        def _boom(*_a, **_k):
            from internal.exception import FailException

            raise FailException("模型配置不存在: x")

        monkeypatch.setattr(admin_routes_8, "_batch_bind_feature_model", _boom)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    "/admin/public-ai-features/batch-bind?account_id={}".format(uuid4()),
                    json={"model_type": "chat", "model_config_id": "x"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "fail"

    def test_model_type_compatible(self):
        """模型池类型与功能类型兼容判定（含历史别名同族）。"""
        compatible = admin_routes_8._is_model_type_compatible
        assert compatible("chat", "chat") is True
        assert compatible("image", "image_generation") is True
        assert compatible("image", "text_to_image") is True
        assert compatible("image_generation", "image") is True
        assert compatible("audio", "speech_to_text") is True
        assert compatible("chat", "image") is False
        assert compatible("embedding", "chat") is False
        assert compatible("chat", "") is False
        assert compatible("chat", None) is False


class TestAdminRoutingLog:
    def _setup(self, monkeypatch):
        from internal.service import RoutingLogService
        from internal.service.routing_log_retention_service import RoutingLogRetentionService

        log_svc = _FakeRoutingLogService()
        retention_svc = _FakeRoutingLogRetentionService()
        _setup(
            monkeypatch,
            {RoutingLogService: log_svc, RoutingLogRetentionService: retention_svc},
        )
        return log_svc, retention_svc

    def test_list(self, monkeypatch):
        log_svc, _ = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/routing-logs?account_id={uuid4()}&status=success&current_page=2&page_size=10"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]["list"]) == 1
        assert log_svc.calls[0][1]["status"] == "success"
        assert log_svc.calls[0][1]["page"] == 2
        assert log_svc.calls[0][1]["page_size"] == 10

    def test_list_forwards_invoke_from_filter(self, monkeypatch):
        log_svc, _ = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/routing-logs?account_id={uuid4()}&invoke_from=assistant_agent"
                )
                return resp

        resp = asyncio.run(_run())
        assert resp.status_code == 200
        assert log_svc.calls[0][1]["invoke_from"] == "assistant_agent"

    def test_detail_returns_full_record(self, monkeypatch):
        log_svc, _ = self._setup(monkeypatch)
        log_id = uuid4()

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/routing-logs/{log_id}?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["id"]
        assert log_svc.calls[0][0] == "detail"

    def test_detail_missing_returns_404(self, monkeypatch):
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/routing-logs/00000000-0000-0000-0000-000000000000?account_id={uuid4()}"
                )
                return resp

        resp = asyncio.run(_run())
        assert resp.status_code == 404

    def test_distribution_returns_400_for_unknown_dimension(self, monkeypatch):
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/routing-logs/distribution?dimension=bogus&account_id={uuid4()}"
                )
                return resp

        resp = asyncio.run(_run())
        assert resp.status_code == 400

    def test_get_retention(self, monkeypatch):
        _, retention_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/routing-logs/retention?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["retention_days"] == 7
        assert retention_svc.calls[0] == ("describe",)

    def test_set_retention(self, monkeypatch):
        _, retention_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/routing-logs/retention?account_id={uuid4()}",
                    json={"retention_days": 30},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["retention_days"] == 30
        assert payload["data"]["redaction_enabled"] is False
        assert retention_svc.calls[1][0] == "set"
        assert retention_svc.calls[1][1] == 30
        assert retention_svc.calls[1][2] is False

    def test_set_retention_invalid(self, monkeypatch):
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/routing-logs/retention?account_id={uuid4()}",
                    json={"retention_days": "abc"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"


class TestAdminResourceEntry:
    def _setup(self, monkeypatch):
        from internal.service.admin_tool_governance_service import AdminToolGovernanceService
        from internal.service import McpService, SkillService

        gov_svc = _FakeAdminToolGovernanceService()
        mcp_svc = _FakeMcpService()
        skill_svc = _FakeSkillService()
        _setup(
            monkeypatch,
            {
                AdminToolGovernanceService: gov_svc,
                McpService: mcp_svc,
                SkillService: skill_svc,
            },
        )
        return gov_svc, mcp_svc, skill_svc

    def test_tools(self, monkeypatch):
        gov_svc, _, _ = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/tools?account_id={uuid4()}&keyword=search&page_size=10")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]["list"]) == 1
        assert gov_svc.calls[0][0] == "policies"
        assert gov_svc.calls[0][1] == "api_tool"
        assert gov_svc.calls[0][4] == "search"

    def test_mcp(self, monkeypatch):
        _, mcp_svc, _ = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/mcp?account_id={uuid4()}&search_word=fake")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]["list"]) == 1
        assert payload["data"]["paginator"]["current_page"] == 1
        assert mcp_svc.calls[0][0] == "mcp"
        assert mcp_svc.calls[0][3] == "fake"

    def test_skills(self, monkeypatch):
        _, _, skill_svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/skills?account_id={uuid4()}&category=general")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]["list"]) == 1
        assert skill_svc.calls[0][0] == "skills"


class TestAdminRecycleBin:
    def _setup(self, monkeypatch):
        from internal.service.recycle_bin_service import RecycleBinService

        svc = _FakeRecycleBinService()
        _setup(monkeypatch, {RecycleBinService: svc})
        return svc

    def test_list(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/recycle-bin?account_id={uuid4()}&resource_type=knowledge_base&status=pending"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["total_record"] == 1
        assert svc.calls[0][1]["status"] == "pending"
        assert svc.calls[0][1]["resource_type"] == "knowledge_base"

    def test_get(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/recycle-bin/1?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["resource_type"] == "knowledge_base"
        assert svc.calls[0] == ("get", 1)

    def test_purge(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.delete(f"/admin/recycle-bin/1?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["released_bytes"] == 456
        assert svc.calls[0][0] == "purge"
        assert svc.calls[0][1] == 1

    def test_restore(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(f"/admin/recycle-bin/1/restore?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert svc.calls[0][0] == "restore"
        assert svc.calls[0][1] == 1


class TestAdminCostStats:
    def _setup(self, monkeypatch):
        from internal.service.cost_stats_service import CostStatsService

        svc = _FakeCostStatsService()
        _setup(monkeypatch, {CostStatsService: svc})
        return svc

    def test_overview(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/cost-stats/overview?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["total_credits"] == 100
        assert svc.calls[0][0] == "overview"

    def test_overview_with_admin_token_uses_injector_service(self, monkeypatch):
        from internal.service.admin_user_service import AdminUserService
        from internal.service.cost_stats_service import CostStatsService

        svc = _FakeCostStatsService()
        account_id = uuid4()
        fake_admin_service = SimpleNamespace(
            get_current_admin_from_token=lambda token: {
                "id": str(uuid4()),
                "account_id": str(account_id),
            }
        )
        monkeypatch.setattr(support, "_load_account", lambda _aid: SimpleNamespace(id=account_id))
        monkeypatch.setattr(
            support,
            "_get_service",
            lambda cls: {CostStatsService: svc, AdminUserService: fake_admin_service}.get(cls),
        )

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    "/admin/cost-stats/overview",
                    headers={"Authorization": "Bearer admin-token"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["total_credits"] == 100
        assert svc.calls[0][0] == "overview"

    def test_by_dimension(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/cost-stats/by-dimension?account_id={uuid4()}&dimension=model&limit=5"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["dimension"] == "model"
        assert svc.calls[0][1] == "model"
        assert svc.calls[0][4] == 5

    def test_timeseries(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/cost-stats/timeseries?account_id={uuid4()}&granularity=hour"
                    "&tz_offset_minutes=480"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        # 时区偏移必须透传到 service（日/小时分桶按本地自然日对齐）
        assert svc.calls[0][4] == 480
        assert payload["data"]["granularity"] == "hour"
        assert svc.calls[0][1] == "hour"


class TestAdminOrchestrationFlag:
    def _setup(self, monkeypatch):
        from internal.service.orchestration_feature_flag_service import (
            OrchestrationFeatureFlagService,
        )

        svc = _FakeOrchestrationFeatureFlagService()
        _setup(monkeypatch, {OrchestrationFeatureFlagService: svc})
        return svc

    def test_list(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/orchestration-flags?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"][0]["code"] == "flag_enable_xxx"
        assert svc.calls[0] == ("list",)

    def test_update(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/orchestration-flags/flag_enable_xxx?account_id={uuid4()}",
                    json={"enabled": True},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["enabled"] is True
        assert svc.calls[0][0] == "update"
        assert svc.calls[0][1] == "flag_enable_xxx"

    def test_update_requires_orchestration_flag_update_permission(self, monkeypatch):
        self._setup(monkeypatch)

        async def _denied(permission_code):
            return None, support._err("forbidden", "无权限执行该操作", 403)

        monkeypatch.setattr(support, "_resolve_admin_permission", _denied)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/orchestration-flags/flag_enable_xxx?account_id={uuid4()}",
                    json={"enabled": True},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 403
        assert payload["code"] == "forbidden"

    def test_update_auth_challenge_rejected_when_all_channels_off(self, monkeypatch):
        from internal.service.orchestration_feature_flag_service import (
            OrchestrationFeatureFlagService,
        )
        from internal.service import auth_switch_service

        svc = _StatefulAuthFlagService()
        _setup(monkeypatch, {OrchestrationFeatureFlagService: svc})
        state = {"AUTH_EMAIL_ENABLED": False, "AUTH_PHONE_ENABLED": False, "AUTH_LOGIN_CHALLENGE_ENABLED": False}
        monkeypatch.setattr(auth_switch_service, "get_auth_switches", lambda session=None: dict(state))

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/orchestration-flags/AUTH_LOGIN_CHALLENGE_ENABLED?account_id={uuid4()}",
                    json={"enabled": True},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"
        assert "至少启用邮箱或手机号通道之一" in payload["message"]
        assert payload["data"] == {"code": [payload["message"]]}

    def test_update_auth_challenge_succeeds_after_channel_enabled(self, monkeypatch):
        from internal.service.orchestration_feature_flag_service import (
            OrchestrationFeatureFlagService,
        )
        from internal.service import auth_switch_service

        svc = _StatefulAuthFlagService()
        _setup(monkeypatch, {OrchestrationFeatureFlagService: svc})
        state = {"AUTH_EMAIL_ENABLED": False, "AUTH_PHONE_ENABLED": False, "AUTH_LOGIN_CHALLENGE_ENABLED": False}
        monkeypatch.setattr(auth_switch_service, "get_auth_switches", lambda session=None: dict(state))

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/orchestration-flags/AUTH_EMAIL_ENABLED?account_id={uuid4()}",
                    json={"enabled": True},
                )
                assert resp.status_code == 200
                state["AUTH_EMAIL_ENABLED"] = True
                resp = await client.post(
                    f"/admin/orchestration-flags/AUTH_LOGIN_CHALLENGE_ENABLED?account_id={uuid4()}",
                    json={"enabled": True},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["enabled"] is True
        assert len([c for c in svc.calls if c[0] == "update"]) == 2


class TestAdminAuditLog:
    def _setup(self, monkeypatch):
        from internal.service.audit_log_service import AuditLogService

        svc = _FakeAuditLogService()
        _setup(monkeypatch, {AuditLogService: svc})
        return svc

    def test_list(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/audit-logs?account_id={uuid4()}&action=update_app&current_page=1"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert len(payload["data"]["list"]) == 1
        assert svc.calls[0][1]["action"] == "update_app"


class TestAdminOrchestrationRelease:
    def _setup(self, monkeypatch):
        from internal.service.orchestration_release_check_service import (
            OrchestrationReleaseCheckService,
        )

        svc = _FakeOrchestrationReleaseCheckService()
        _setup(monkeypatch, {OrchestrationReleaseCheckService: svc})
        return svc

    def test_get_report(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/orchestration-release-check?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["test_status"] == {"passed": True}
        assert svc.calls[0] == ("build",)


class TestAdminUploadFile:
    def _setup(self, monkeypatch):
        from internal.service import CosService

        svc = _FakeCosService()
        _setup(monkeypatch, {CosService: svc})
        return svc

    def test_upload_image(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/upload-files/image?account_id={uuid4()}",
                    files={
                        "file": FileStorage(stream=io.BytesIO(b"img"), filename="a.png")
                    },
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["image_url"] == "https://cdn.example/key.png"
        assert svc.calls[0][0] == "upload"
        assert svc.calls[0][1] == "a.png"

    def test_upload_image_empty(self, monkeypatch):
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(f"/admin/upload-files/image?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"


class TestAdminMailConfig:
    def _setup(self, monkeypatch, *, svc=None):
        from internal.service.mail_config_service import MailConfigService

        svc = svc or _FakeMailConfigService()
        _setup(
            monkeypatch,
            {MailConfigService: svc},
        )

        async def _resolve_admin_permission(permission_code):
            return {
                "id": str(uuid4()),
                "permissions": ["system_config:manage"],
            }, None

        monkeypatch.setattr(support, "_resolve_admin_permission", _resolve_admin_permission)
        return svc

    def test_get(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/mail-config?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["configs"]["smtp_host"] == "smtp.qq.com"
        assert svc.calls[0] == ("get",)

    def test_put(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.put(
                    f"/admin/mail-config?account_id={uuid4()}",
                    json={"configs": {"smtp_host": "smtp.qq.com", "use_tls": True}},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["configs"]["smtp_host"] == "smtp.qq.com"
        assert svc.calls[0] == ("update", {"smtp_host": "smtp.qq.com", "use_tls": True})

    def test_put_validate_error(self, monkeypatch):
        svc = _FakeMailConfigService(update_error=ValueError("smtp_host 不能为空"))
        self._setup(monkeypatch, svc=svc)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.put(
                    f"/admin/mail-config?account_id={uuid4()}",
                    json={"configs": {}},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"

    def test_post_test(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/mail-config/test?account_id={uuid4()}",
                    json={"to": "ops@x.com"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["ok"] is True
        assert svc.calls[0] == ("test", "ops@x.com")

    def test_post_test_smtp_failure(self, monkeypatch):
        svc = _FakeMailConfigService(test_error=RuntimeError("smtp down"))
        self._setup(monkeypatch, svc=svc)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/mail-config/test?account_id={uuid4()}",
                    json={"to": "ops@x.com"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["ok"] is False
        assert "smtp down" in payload["data"]["detail"]


class _FakeMailConfigService:
    def __init__(self, *, update_error=None, test_error=None):
        self.calls = []
        self._update_error = update_error
        self._test_error = test_error

    def get_config(self):
        self.calls.append(("get",))
        return {
            "smtp_host": "smtp.qq.com",
            "smtp_port": "587",
            "use_tls": True,
            "use_ssl": False,
            "username": "noreply@x.com",
            "password": "authcode",
            "default_sender": "noreply@x.com",
            "from_name": "平台",
            "timeout": "30",
        }

    def update_config(self, payload):
        self.calls.append(("update", payload))
        if self._update_error is not None:
            raise self._update_error
        cfg = self.get_config()
        cfg.update(payload or {})
        return cfg

    def send_test(self, *, recipient):
        self.calls.append(("test", recipient))
        if self._test_error is not None:
            raise self._test_error
        return {"ok": True, "detail": {"server": "smtp.qq.com", "recipients": 1}}


class TestAdminSmsConfig:
    def _setup(self, monkeypatch, *, svc=None):
        from internal.service.sms_service import SmsService

        svc = svc or _FakeSmsConfigService()
        _setup(
            monkeypatch,
            {SmsService: svc},
        )

        async def _resolve_admin_permission(permission_code):
            return {
                "id": str(uuid4()),
                "permissions": ["system_config:manage"],
            }, None

        monkeypatch.setattr(support, "_resolve_admin_permission", _resolve_admin_permission)
        return svc

    def test_get(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(f"/admin/sms-config?account_id={uuid4()}")
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["configs"]["provider"] == "aliyun"
        assert svc.calls[0] == ("get",)

    def test_put(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.put(
                    f"/admin/sms-config?account_id={uuid4()}",
                    json={"configs": {"provider": "aliyun", "access_key": "AKID"}},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["configs"]["provider"] == "aliyun"
        assert svc.calls[0] == ("update", {"provider": "aliyun", "access_key": "AKID"})

    def test_put_validate_error(self, monkeypatch):
        svc = _FakeSmsConfigService(update_error=ValueError("provider 仅支持 aliyun/tencent"))
        self._setup(monkeypatch, svc=svc)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.put(
                    f"/admin/sms-config?account_id={uuid4()}",
                    json={"configs": {"provider": "aws"}},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"

    def test_post_test(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/sms-config/test?account_id={uuid4()}",
                    json={"to": "13800138000"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["ok"] is True
        assert svc.calls[0] == ("test", "13800138000")

    def test_post_test_failure(self, monkeypatch):
        svc = _FakeSmsConfigService(test_error=RuntimeError("阿里云短信失败: isv.ERROR"))
        self._setup(monkeypatch, svc=svc)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.post(
                    f"/admin/sms-config/test?account_id={uuid4()}",
                    json={"to": "13800138000"},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["ok"] is False
        assert "isv.ERROR" in payload["data"]["detail"]


class _FakeSmsConfigService:
    def __init__(self, *, update_error=None, test_error=None):
        self.calls = []
        self._update_error = update_error
        self._test_error = test_error

    def get_config(self):
        self.calls.append(("get",))
        return {
            "provider": "aliyun",
            "access_key": "AKID",
            "access_secret": "SECRET",
            "sign_name": "平台",
            "region": "cn-hangzhou",
            "sdk_app_id": "",
            "verify_code_template": "SMS_1",
        }

    def get_masked_config(self):
        cfg = self.get_config()
        cfg["access_key"] = "******"
        cfg["access_secret"] = "******"
        return cfg

    def update_config(self, payload):
        self.calls.append(("update", payload))
        if self._update_error is not None:
            raise self._update_error
        cfg = self.get_config()
        cfg.update(payload or {})
        return cfg

    def send_test(self, *, recipient):
        self.calls.append(("test", recipient))
        if self._test_error is not None:
            raise self._test_error
        return {"ok": True, "provider": "aliyun", "code": "OK"}


class TestAdminGlobalControlConfig:
    """admin「系统配置 → 全局控制配置」（global_control_config 单行 JSONB）路由测试。"""

    def _setup(self, monkeypatch):
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        svc = _FakeGlobalControlConfigService()
        _setup(monkeypatch, {GlobalControlConfigService: svc})
        return svc

    def test_get(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    f"/admin/global-control-config?account_id={uuid4()}"
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["code"] == "success"
        assert payload["data"]["configs"]["media_fetch"]["enabled"] is False
        assert svc.calls[0] == ("get_all",)

    def test_put(self, monkeypatch):
        svc = self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.put(
                    f"/admin/global-control-config?account_id={uuid4()}",
                    json={
                        "section": "media_fetch",
                        "configs": {"enabled": True, "max_bytes_fallback": 200},
                    },
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 200
        assert payload["data"]["section"] == "media_fetch"
        assert payload["data"]["configs"]["enabled"] is True
        assert svc.calls[0] == ("update", "media_fetch", {"enabled": True, "max_bytes_fallback": 200})

    def test_put_validate_error(self, monkeypatch):
        self._setup(monkeypatch)

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.put(
                    f"/admin/global-control-config?account_id={uuid4()}",
                    json={"section": "unknown_section", "configs": {"enabled": True}},
                )
                return resp, await resp.json

        resp, payload = asyncio.run(_run())
        assert resp.status_code == 400
        assert payload["code"] == "validate_error"
        assert "unknown_section" in payload["message"]


class _FakeGlobalControlConfigService:
    def __init__(self):
        self.calls = []
        self._all = {
            "runtime_fallback": {"enabled": True, "retry_attempts": 5},
            "media_fetch": {"enabled": False, "max_bytes_fallback": 536870912},
            "agent_checkpoint": {"enabled": False},
            "skill_catalog_sync": {"enabled": False},
            "image_request_policy": {"policy": "strict"},
            "vision_fallback": {"provider": "", "model": ""},
        }

    def get_all_configs(self):
        self.calls.append(("get_all",))
        return dict(self._all)

    def update_config(self, section, patch):
        self.calls.append(("update", section, patch))
        if section not in self._all:
            raise ValueError(f"不支持的配置分组: {section}")
        merged = {**self._all[section], **patch}
        self._all[section] = merged
        return dict(merged)


class TestAdminCostStatsValidation:
    def test_by_dimension_unknown_dimension_returns_400(self, monkeypatch):
        from internal.service.cost_stats_service import CostStatsService

        class _RaisingService:
            def by_dimension(self, **_kwargs):
                raise ValueError("不支持的维度: bogus")

            def timeseries(self, **_kwargs):
                raise ValueError("不支持的粒度: bogus")

        _setup(monkeypatch, {CostStatsService: _RaisingService()})

        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                bad_dim = await client.get(
                    f"/admin/cost-stats/by-dimension?dimension=bogus&account_id={uuid4()}"
                )
                bad_gran = await client.get(
                    f"/admin/cost-stats/timeseries?granularity=bogus&account_id={uuid4()}"
                )
                return bad_dim, bad_gran

        bad_dim, bad_gran = asyncio.run(_run())
        assert bad_dim.status_code == 400
        assert bad_gran.status_code == 400
