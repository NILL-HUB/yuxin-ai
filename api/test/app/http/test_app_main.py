import runpy
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import app.http.module as http_module


class _FakeAppService:
    def __init__(self, prewarm_calls):
        self._prewarm_calls = prewarm_calls

    def prewarm_assistant_mcp_tool_snapshots(self):
        self._prewarm_calls.append(True)
        return [{"binding_identity": "global-mcp", "tool_definitions": [{"name": "weather"}]}]


class _FakeSkillService:
    def __init__(self, sync_calls):
        self._sync_calls = sync_calls

    def ensure_local_catalog_synced(self, force=False):
        self._sync_calls.append(force)
        return 51


class _FakeInjector:
    def __init__(self, *, prewarm_calls=None, sync_calls=None):
        self.requested_classes = []
        self._prewarm_calls = prewarm_calls if prewarm_calls is not None else []
        self._sync_calls = sync_calls if sync_calls is not None else []
        self._app_service = _FakeAppService(self._prewarm_calls)
        self._skill_service = _FakeSkillService(self._sync_calls)

    def get(self, cls):
        self.requested_classes.append(cls)
        if cls.__name__ == "AppService":
            return self._app_service
        if cls.__name__ == "SkillService":
            return self._skill_service
        return SimpleNamespace()


def _make_fake_http(run_calls):
    class _FakeHttp:
        def __init__(self, *_args, **_kwargs):
            conf = _kwargs.get("conf")
            self.config = dict(vars(conf)) if conf is not None else {}

        @contextmanager
        def app_context(self):
            yield self

        def run(self, **kwargs):
            run_calls.append(kwargs)

    return _FakeHttp


def _run_app_module(monkeypatch, *, extra_env=None, prewarm_calls=None, sync_calls=None):
    import internal.server as server_module

    run_calls = []

    monkeypatch.setattr(server_module, "Http", _make_fake_http(run_calls))
    monkeypatch.setattr(http_module, "injector", _FakeInjector(prewarm_calls=prewarm_calls, sync_calls=sync_calls))
    # 避免模块级 init_runtime 污染全局容器
    monkeypatch.setattr("internal.context.init_runtime", lambda _app: None)
    monkeypatch.setenv("MODE", "celery")
    monkeypatch.setenv("SKILL_CATALOG_SYNC_ENABLED", "false")
    monkeypatch.setenv("ASSISTANT_MCP_BINDINGS", "[]")
    monkeypatch.setenv("APP_DEBUG", "0")
    if extra_env:
        for key, value in extra_env.items():
            monkeypatch.setenv(key, value)

    monkeypatch.delitem(sys.modules, "app.http.app", raising=False)
    module_globals = runpy.run_module("app.http.app", run_name="__main__")
    return module_globals, run_calls


def test_app_module_should_bootstrap_container_without_direct_run(monkeypatch):
    module_globals, run_calls = _run_app_module(monkeypatch)

    # 新入口契约：HTTP 由 uvicorn 承载，__main__ 不再直接 run 开发服务器
    assert run_calls == []
    # 阶段 C：celery 为独立 Celery 实例
    assert module_globals["celery"].main == "llmops"


def test_app_module_should_prewarm_assistant_mcp_snapshots_when_env_requests_it(
    monkeypatch,
):
    prewarm_calls = []
    sync_calls = []
    module_globals, run_calls = _run_app_module(
        monkeypatch,
        extra_env={
            "MODE": "api",
            "SKILL_CATALOG_SYNC_ENABLED": "true",
            "ASSISTANT_MCP_BINDINGS": '[{"name":"global-mcp","transport":"streamable_http","url":"https://mcp.example.com","enabled":true}]',
            "APP_DEBUG": "1",
        },
        prewarm_calls=prewarm_calls,
        sync_calls=sync_calls,
    )

    assert run_calls == []
    # 2026-11-13：启动时**不再**调用 `AppService.prewarm_assistant_mcp_tool_snapshots()`
    # ——该方法根本不存在（每次启动都 AttributeError，是断链）。首页助手 MCP 工具改为
    # **运行时按需加载**（`assistant_agent_service._build_assistant_runtime_tools`），
    # 快照预热由 Celery `prewarm_mcp_tool_snapshots` 负责。
    assert prewarm_calls == [], "启动时不得再调不存在的快照预热方法"
    assert sync_calls == [False]
    assert module_globals["celery"].main == "llmops"
