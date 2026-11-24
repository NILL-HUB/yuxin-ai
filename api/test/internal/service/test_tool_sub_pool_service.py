"""工具子池服务与执行位置过滤单测（I-010）。

覆盖：
1. `ToolSubPoolService` 的正向/反向查询、实例内记忆、查询异常降级；
2. `filter_tools_for_execution_target`：云端剔除本机工具 / 设备保留 / 未注入目标不过滤 /
   池查询故障时不过滤（容错）；
3. 装配接线：`AppRuntimeService.build_runtime_tools_for_config` 的显式参数与
   `runtime_context` 回退；`AssistantAgentService._mount_runtime_tools` 的
   预挂载/动态挂载统一过滤。
"""
from types import SimpleNamespace
from uuid import uuid4

from internal.entity.execution_target_entity import ExecutionTarget
from internal.service.app_runtime_service import AppRuntimeService
from internal.service.assistant_agent_service import AssistantAgentService
from internal.service.tool_sub_pool_service import (
    LOCAL_DEVICE_POOL_NAME,
    TOOL_POOL_TYPE,
    ToolSubPoolService,
    filter_tools_for_execution_target,
)


class _QueryStub:
    """最小查询链替身：query().join().filter().order_by().all()。"""

    def __init__(self, *, rows=None, error=None):
        self._rows = list(rows or [])
        self._error = error
        self.chain = []

    def join(self, *args, **kwargs):
        self.chain.append("join")
        return self

    def filter(self, *args, **kwargs):
        self.chain.append("filter")
        return self

    def order_by(self, *args, **kwargs):
        self.chain.append("order_by")
        return self

    def all(self):
        if self._error is not None:
            raise self._error
        return list(self._rows)


class _SessionStub:
    def __init__(self, *, rows=None, error=None):
        self._query = _QueryStub(rows=rows, error=error)
        self.query_calls = []

    def query(self, *args, **kwargs):
        self.query_calls.append((args, kwargs))
        return self._query


def _names(*values):
    return [(value,) for value in values]


def _tools(*names):
    return [SimpleNamespace(name=name) for name in names]


class TestToolSubPoolService:
    def test_list_tool_names_in_pool_returns_set(self):
        session = _SessionStub(rows=_names("os_terminal", "os_file_task", "os_terminal"))
        service = ToolSubPoolService(session=session)

        result = service.list_tool_names_in_pool(
            TOOL_POOL_TYPE, LOCAL_DEVICE_POOL_NAME, "builtin"
        )

        assert result == {"os_terminal", "os_file_task"}
        assert session.query_calls, "必须走到数据库查询"

    def test_list_pool_names_for_tool_returns_names_in_order(self):
        session = _SessionStub(rows=_names(LOCAL_DEVICE_POOL_NAME))
        service = ToolSubPoolService(session=session)

        result = service.list_pool_names_for_tool("builtin", "os_terminal")

        assert result == [LOCAL_DEVICE_POOL_NAME]

    def test_list_pool_names_for_tool_empty_name_skips_query(self):
        session = _SessionStub(rows=_names(LOCAL_DEVICE_POOL_NAME))
        service = ToolSubPoolService(session=session)

        assert service.list_pool_names_for_tool("builtin", "  ") == []
        assert session.query_calls == []

    def test_is_tool_local_device_true_and_false(self):
        session = _SessionStub(rows=_names("os_terminal"))
        service = ToolSubPoolService(session=session)

        assert service.is_tool_local_device("builtin", "os_terminal") is True
        assert service.is_tool_local_device("builtin", "web_search") is False

    def test_is_tool_local_device_uses_instance_memo(self):
        """同一实例内只查一次池成员，避免逐个工具过滤时 N 次查询。"""
        session = _SessionStub(rows=_names("os_terminal"))
        service = ToolSubPoolService(session=session)

        service.is_tool_local_device("builtin", "os_terminal")
        service.is_tool_local_device("builtin", "os_file_task")
        service.is_tool_local_device("builtin", "computer_action")

        assert len(session.query_calls) == 1

    def test_query_failure_degrades_to_empty(self):
        """池服务故障不得阻断装配：返回空集合/空列表/False 并记 warning。"""
        session = _SessionStub(error=RuntimeError("db down"))
        service = ToolSubPoolService(session=session)

        assert service.list_tool_names_in_pool(TOOL_POOL_TYPE, LOCAL_DEVICE_POOL_NAME) == set()
        assert service.list_pool_names_for_tool("builtin", "os_terminal") == []
        assert service.is_tool_local_device("builtin", "os_terminal") is False


class TestFilterToolsForExecutionTarget:
    def test_cloud_excludes_local_device_tools(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal", "os_file_task"},
        )
        tools = _tools("os_terminal", "os_file_task", "web_search")

        result = filter_tools_for_execution_target(tools, ExecutionTarget.cloud())

        assert [tool.name for tool in result] == ["web_search"]

    def test_device_keeps_local_device_tools(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )
        tools = _tools("os_terminal", "web_search")

        result = filter_tools_for_execution_target(
            tools, ExecutionTarget.device("device-1")
        )

        assert [tool.name for tool in result] == ["os_terminal", "web_search"]

    def test_no_execution_target_keeps_all_tools(self, monkeypatch):
        """历史后台链路未注入执行目标：保持原有全量工具，不引入行为变化。"""
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )
        tools = _tools("os_terminal", "web_search")

        result = filter_tools_for_execution_target(tools, None)

        assert [tool.name for tool in result] == ["os_terminal", "web_search"]

    def test_pool_query_failure_does_not_filter(self):
        """池查询异常 → 空成员集合 → 不过滤（容错，不让池故障阻断装配）。"""
        broken_session = SimpleNamespace(
            query=lambda *_args, **_kwargs: _QueryStub(error=RuntimeError("db down"))
        )
        service = ToolSubPoolService(session=broken_session)
        tools = _tools("os_terminal", "web_search")

        result = filter_tools_for_execution_target(
            tools, ExecutionTarget.cloud(), service=service
        )

        assert [tool.name for tool in result] == ["os_terminal", "web_search"]


def _runtime_config_service(tools):
    return SimpleNamespace(
        get_langchain_tools_by_tools_config=lambda *_args, **_kwargs: list(tools),
        get_langchain_tools_by_mcp_bindings=lambda *_args, **_kwargs: [],
        get_langchain_tools_by_workflow_ids=lambda *_args, **_kwargs: [],
    )


class TestAppRuntimeAssemblyFilter:
    """装配层接线：过滤必须发生在 build_runtime_tools_for_config 内部。"""

    def _build(self, *, execution_target=None, runtime_context=None):
        return AppRuntimeService.build_runtime_tools_for_config(
            app_config_service=_runtime_config_service(
                _tools("os_terminal", "web_search")
            ),
            retrieval_service=SimpleNamespace(),
            account=SimpleNamespace(id=uuid4()),
            app_id=uuid4(),
            draft_app_config={},
            flask_app="flask-app",
            runtime_context=runtime_context,
            execution_target=execution_target,
        )

    def test_cloud_target_excludes_local_tools(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )

        result = self._build(execution_target=ExecutionTarget.cloud())

        assert [tool.name for tool in result] == ["web_search"]

    def test_device_target_keeps_local_tools(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )

        result = self._build(execution_target=ExecutionTarget.device("device-1"))

        assert [tool.name for tool in result] == ["os_terminal", "web_search"]

    def test_runtime_context_execution_target_is_read(self, monkeypatch):
        """上游把目标放进 runtime_context 时同样生效（最小改动接入路径）。"""
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )

        result = self._build(
            runtime_context={"execution_target": ExecutionTarget.cloud()}
        )

        assert [tool.name for tool in result] == ["web_search"]

    def test_missing_target_keeps_all_tools(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )

        result = self._build()

        assert [tool.name for tool in result] == ["os_terminal", "web_search"]


class TestAssistantMountFilter:
    """助手装配接线：预挂载与动态挂载都走同一过滤入口。"""

    def test_mount_prebound_filters_local_tools_on_cloud(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )
        service = AssistantAgentService.__new__(AssistantAgentService)

        result = AssistantAgentService._mount_runtime_tools(
            service,
            prebound_tools=_tools("os_terminal", "web_search"),
            routing_decision=None,
            account_id="account-1",
            message_id="message-1",
            execution_target=ExecutionTarget.cloud(),
        )

        assert [tool.name for tool in result] == ["web_search"]

    def test_mount_prebound_keeps_local_tools_on_device(self, monkeypatch):
        monkeypatch.setattr(
            ToolSubPoolService,
            "list_tool_names_in_pool",
            lambda self, *_args, **_kwargs: {"os_terminal"},
        )
        service = AssistantAgentService.__new__(AssistantAgentService)

        result = AssistantAgentService._mount_runtime_tools(
            service,
            prebound_tools=_tools("os_terminal", "web_search"),
            routing_decision=None,
            account_id="account-1",
            message_id="message-1",
            execution_target=ExecutionTarget.device("device-1"),
        )

        assert [tool.name for tool in result] == ["os_terminal", "web_search"]
