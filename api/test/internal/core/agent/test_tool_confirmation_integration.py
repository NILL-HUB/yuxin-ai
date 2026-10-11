from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.extension.database_extension import db


@contextmanager
def _fake_app_session_scope():
    """单测替身：生产路径用 app_session_scope 归还 session（需 app context），
    单测无 app context，退化为直接进入（查询用 db.sync_auto_commit 替身）。"""
    yield None


def _patch_session_scope(monkeypatch) -> None:
    monkeypatch.setattr(
        "internal.lib.runtime_context.app_session_scope", _fake_app_session_scope
    )


class _QueryStub:
    def __init__(self, *, one_or_none_result=None):
        self._one_or_none_result = one_or_none_result

    def filter(self, *_args, **_kwargs):
        return self

    def filter_by(self, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result


def _agent_stub(**overrides):
    """构造 FunctionCallAgent 的实例替身。

    替身只覆盖测试关心的少量状态，但必须带上生产代码会用到的类常量与方法
    （等待窗口、轮询间隔、挂起宽限、可读动作翻译、挂起登记等）——否则生产代码
    一新增类成员调用，测试就会以「stub 缺属性」假失败，掩盖真实回归。
    实例方法按 MethodType 绑定到替身，使 `self.xxx(...)` 调用语义与生产一致。
    """
    import inspect
    import types

    stub = SimpleNamespace(
        # 生产代码在挂起/续跑路径读取 agent_config（checkpoint 线程、运行上下文）
        agent_config=SimpleNamespace(
            checkpoint_thread_id="",
            runtime_context=None,
            user_id=None,
        )
    )
    for name in (
        "_CONFIRMATION_WAIT_SECONDS",
        "_CONFIRMATION_POLL_INTERVAL_SECONDS",
        "_CONFIRMATION_SUSPEND_GRACE_SECONDS",
        "_update_confirmation_summary",
        "_describe_tool_action",
        "_suspend_confirmation",
    ):
        if not hasattr(FunctionCallAgent, name):
            continue
        member = getattr(FunctionCallAgent, name)
        if inspect.isfunction(member):
            setattr(stub, name, types.MethodType(member, stub))
        else:
            setattr(stub, name, member)
    for key, value in overrides.items():
        setattr(stub, key, value)
    return stub


class TestToolConfirmationIntegration:
    def test_queue_event_should_include_tool_confirmation_required(self):
        assert QueueEvent.TOOL_CONFIRMATION_REQUIRED.value == "tool_confirmation_required"

    def test_os_file_task_is_not_high_risk(self):
        """os_file_task 移出高风险名单：写前快照兜底，修改本机文件不再弹确认。"""
        policy = ToolPolicy()
        assert policy.is_high_risk_tool("os_file_task") is False
        assert policy.is_high_risk_tool("run_os_task") is False
        # 其余高风险工具不受影响
        assert policy.is_high_risk_tool("send_email") is True
        assert policy.is_high_risk_tool("execute_code") is True

    def test_wait_for_confirmation_returns_redirect_when_correction_sent(self, monkeypatch):
        account_id = uuid4()
        confirmation_id = uuid4()
        confirmation = SimpleNamespace(
            id=confirmation_id,
            owner_account_id=account_id,
            status="pending",
        )

        @contextmanager
        def _fake_auto_commit():
            session = SimpleNamespace(
                query=lambda _model: _QueryStub(one_or_none_result=confirmation)
            )
            yield session

        monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
        _patch_session_scope(monkeypatch)
        monkeypatch.setattr(
            "internal.core.agent.agents.function_call_agent._consume_redirect",
            lambda _cid: "只清理回收站",
        )
        agent = _agent_stub(
            _resolve_tool_session_context=lambda _state: ("", ""),
            _CONFIRMATION_WAIT_SECONDS=10,
            _CONFIRMATION_POLL_INTERVAL_SECONDS=0.01,
            _update_confirmation_summary=lambda *_a, **_kw: None,
        )

        result = FunctionCallAgent._wait_for_confirmation(
            agent,
            confirmation_id,
            account_id=account_id,
        )

        assert result.startswith("redirect:")
        assert result == "redirect:只清理回收站"

    def test_create_tool_confirmation_should_use_agent_config_user_id(self, monkeypatch):
        captured = {}

        @contextmanager
        def _fake_auto_commit():
            session = SimpleNamespace(add=lambda confirmation: captured.update(confirmation=confirmation))
            yield session

        monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
        _patch_session_scope(monkeypatch)
        user_id = uuid4()
        agent = _agent_stub(
            agent_config=SimpleNamespace(user_id=user_id),
            _resolve_tool_session_context=lambda _state: ("", ""),
        )
        state = {"user_id": None, "account_id": None}
        tool_call = {
            "name": "send_email",
            "args": {"to": "a@b.c", "subject": "hi"},
            "id": "call-1",
        }

        result = FunctionCallAgent._create_tool_confirmation(
            agent,
            state,
            tool_call,
            ToolPolicy(),
        )

        assert result is not None
        assert captured["confirmation"].owner_account_id == user_id
        assert captured["confirmation"].tool_name == "send_email"

    def test_wait_for_confirmation_should_resume_after_user_confirms(self, monkeypatch):
        account_id = uuid4()
        confirmation = SimpleNamespace(
            id=uuid4(),
            owner_account_id=account_id,
            status="confirmed",
        )

        @contextmanager
        def _fake_auto_commit():
            session = SimpleNamespace(
                query=lambda _model: _QueryStub(one_or_none_result=confirmation)
            )
            yield session

        monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
        _patch_session_scope(monkeypatch)
        agent = _agent_stub(
            _resolve_tool_session_context=lambda _state: ("", ""),
            _CONFIRMATION_WAIT_SECONDS=10,
            _CONFIRMATION_POLL_INTERVAL_SECONDS=0.01,
        )

        result = FunctionCallAgent._wait_for_confirmation(
            agent,
            confirmation.id,
            account_id=account_id,
        )

        assert result == "confirmed"

    def test_wait_for_confirmation_should_timeout_when_user_does_not_respond(self, monkeypatch):
        confirmation = SimpleNamespace(status="pending")

        @contextmanager
        def _fake_auto_commit():
            session = SimpleNamespace(
                query=lambda _model: _QueryStub(one_or_none_result=confirmation)
            )
            yield session

        monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
        _patch_session_scope(monkeypatch)
        # 显式声明前提：挂起-复活关闭时，等待窗口耗尽按既有安全默认返回 timeout。
        # 不 mock 时会读到真实 admin 配置（approval_suspend_resume.enabled）——
        # 该开关打开后同一路径返回 suspend，用例会随环境静默换分支而误红。
        monkeypatch.setattr(
            "internal.core.agent.agents.function_call_agent._confirmation_suspend_enabled",
            lambda: False,
        )
        agent = _agent_stub(
            _resolve_tool_session_context=lambda _state: ("", ""),
            _CONFIRMATION_WAIT_SECONDS=10,
            _CONFIRMATION_POLL_INTERVAL_SECONDS=0.01,
        )

        result = FunctionCallAgent._wait_for_confirmation(
            agent,
            uuid4(),
            account_id=uuid4(),
            timeout_seconds=0.02,
            poll_interval=0.01,
        )

        assert result == "timeout"

    def test_wait_for_confirmation_should_suspend_when_enabled(self, monkeypatch):
        """挂起-复活开启时，等待窗口耗尽登记挂起（而非自动取消）。"""
        confirmation = SimpleNamespace(status="pending")

        @contextmanager
        def _fake_auto_commit():
            session = SimpleNamespace(
                query=lambda _model: _QueryStub(one_or_none_result=confirmation)
            )
            yield session

        monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
        _patch_session_scope(monkeypatch)
        monkeypatch.setattr(
            "internal.core.agent.agents.function_call_agent._confirmation_suspend_enabled",
            lambda: True,
        )
        agent = _agent_stub(
            _resolve_tool_session_context=lambda _state: ("", ""),
            _CONFIRMATION_WAIT_SECONDS=10,
            _CONFIRMATION_POLL_INTERVAL_SECONDS=0.01,
            _suspend_confirmation=lambda *_a, **_kw: "suspend",
        )

        result = FunctionCallAgent._wait_for_confirmation(
            agent,
            uuid4(),
            account_id=uuid4(),
            timeout_seconds=0.02,
            poll_interval=0.01,
        )

        assert result == "suspend"

    def test_wait_for_confirmation_should_expire_scoped_session_before_polling(self, monkeypatch):
        confirmation = SimpleNamespace(status="confirmed")
        expire_calls = []

        class _SessionStub:
            def expire_all(self):
                expire_calls.append(True)

            def query(self, _model):
                return _QueryStub(one_or_none_result=confirmation)

        @contextmanager
        def _fake_auto_commit():
            yield _SessionStub()

        monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
        _patch_session_scope(monkeypatch)
        agent = _agent_stub(
            _resolve_tool_session_context=lambda _state: ("", ""),
            _CONFIRMATION_WAIT_SECONDS=10,
            _CONFIRMATION_POLL_INTERVAL_SECONDS=0.01,
        )

        result = FunctionCallAgent._wait_for_confirmation(
            agent,
            uuid4(),
            account_id=uuid4(),
        )

        assert result == "confirmed"
        assert expire_calls


    def test_tool_policy_should_identify_dangerous_tools(self):
        policy = ToolPolicy()
        assert policy.is_dangerous_tool("drop_table") is True
        assert policy.is_dangerous_tool("format_disk") is True
        assert policy.is_dangerous_tool("execute_shell") is True
        assert policy.is_dangerous_tool("safe_tool") is False
        assert policy.is_dangerous_tool("") is False
        assert policy.is_dangerous_tool(None) is False

    def test_tool_policy_should_identify_high_risk_tools(self):
        policy = ToolPolicy()
        assert policy.is_high_risk_tool("send_email") is True
        assert policy.is_high_risk_tool("execute_sql") is True
        assert policy.is_high_risk_tool("deploy_application") is True
        assert policy.is_high_risk_tool("delete_resource") is True
        assert policy.is_high_risk_tool("modify_billing") is True
        assert policy.is_high_risk_tool("transfer_funds") is True
        assert policy.is_high_risk_tool("execute_code") is True
        assert policy.is_high_risk_tool("browser_action") is True
        assert policy.is_high_risk_tool("computer_action") is True
        assert policy.is_high_risk_tool("safe_tool") is False
        assert policy.is_high_risk_tool("") is False

    def test_tool_policy_should_not_treat_safe_tool_as_dangerous(self):
        policy = ToolPolicy()
        assert policy.is_dangerous_tool("dataset_retrieval") is False
        assert policy.is_high_risk_tool("dataset_retrieval") is False

    def test_tool_policy_high_risk_and_dangerous_should_be_disjoint(self):
        policy = ToolPolicy()
        for name in policy.high_risk_tool_names:
            assert policy.is_dangerous_tool(name) is False
        for name in policy.dangerous_tool_names:
            assert policy.is_high_risk_tool(name) is False

    def test_risk_level_should_include_sensitive_and_dangerous(self):
        from internal.entity.tool_inventory_entity import RiskLevel
        assert RiskLevel.DANGEROUS.value == "dangerous"
        assert RiskLevel.SENSITIVE.value == "sensitive"
        assert RiskLevel.SAFE.value == "safe"
        assert RiskLevel.LOW.value == "low"
        assert RiskLevel.MEDIUM.value == "medium"
        assert RiskLevel.HIGH.value == "high"

    def test_tool_invoker_security_error_should_reject_dangerous(self):
        from internal.entity.tool_inventory_entity import RiskLevel
        from internal.service.tool_invoker_service import ToolInvokerService

        tool = SimpleNamespace(metadata={"risk_level": RiskLevel.DANGEROUS.value, "user_scope": "system"})
        request = SimpleNamespace(account_id=str(uuid4()), arguments={})
        result = ToolInvokerService._security_error(tool, request, confirmed=False)
        assert result is not None
        assert result["error_code"] == "forbidden"

    def test_tool_invoker_security_error_should_require_confirmation_for_sensitive(self):
        from internal.entity.tool_inventory_entity import RiskLevel
        from internal.service.tool_invoker_service import ToolInvokerService

        tool = SimpleNamespace(metadata={"risk_level": RiskLevel.SENSITIVE.value, "user_scope": "system"})
        request = SimpleNamespace(account_id=str(uuid4()), arguments={})
        result = ToolInvokerService._security_error(tool, request, confirmed=False)
        assert result is not None
        assert result["error_code"] == "confirmation_required"

        result_confirmed = ToolInvokerService._security_error(tool, request, confirmed=True)
        assert result_confirmed is None

    def test_tool_invoker_security_error_should_require_confirmation_for_high(self):
        from internal.entity.tool_inventory_entity import RiskLevel
        from internal.service.tool_invoker_service import ToolInvokerService

        tool = SimpleNamespace(metadata={"risk_level": RiskLevel.HIGH.value, "user_scope": "system"})
        request = SimpleNamespace(account_id=str(uuid4()), arguments={})
        result = ToolInvokerService._security_error(tool, request, confirmed=False)
        assert result is not None
        assert result["error_code"] == "confirmation_required"

    def test_tool_invoker_security_error_should_pass_safe_tool(self):
        from internal.entity.tool_inventory_entity import RiskLevel
        from internal.service.tool_invoker_service import ToolInvokerService

        tool = SimpleNamespace(metadata={"risk_level": RiskLevel.SAFE.value, "user_scope": "system"})
        request = SimpleNamespace(account_id=str(uuid4()), arguments={})
        result = ToolInvokerService._security_error(tool, request, confirmed=False)
        assert result is None
