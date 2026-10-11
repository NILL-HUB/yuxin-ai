from types import SimpleNamespace

from internal.model.tool_governance_entity import ToolGovernancePolicy
from internal.service.smart_approval_policy_service import SmartApprovalPolicyService


class _FakeQuery:
    def __init__(self, policy):
        self._policy = policy

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        if self._policy is None:
            return None
        if not self._policy.enabled or self._policy.require_confirmation:
            return None
        return self._policy


class _FakeSession:
    def __init__(self, policy):
        self._policy = policy

    def query(self, model):
        assert model is ToolGovernancePolicy
        return _FakeQuery(self._policy)


class _FakeDb:
    def __init__(self, policy):
        self.session = _FakeSession(policy)


def _policy(**overrides):
    base = {
        "tool_name": "run_os_task",
        "enabled": True,
        "require_confirmation": False,
        "risk_level": "high",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_auto_approve_when_policy_marks_not_require_confirmation():
    service = SmartApprovalPolicyService(db=_FakeDb(_policy()))

    assert service.should_auto_approve("run_os_task") is True


def test_does_not_auto_approve_when_no_policy():
    service = SmartApprovalPolicyService(db=_FakeDb(None))

    assert service.should_auto_approve("run_os_task") is False


def test_does_not_auto_approve_dangerous_policy():
    service = SmartApprovalPolicyService(
        db=_FakeDb(_policy(risk_level="dangerous"))
    )

    assert service.should_auto_approve("run_os_task") is False


def test_does_not_auto_approve_when_require_confirmation_true():
    service = SmartApprovalPolicyService(
        db=_FakeDb(_policy(require_confirmation=True))
    )

    assert service.should_auto_approve("run_os_task") is False


def test_does_not_auto_approve_dangerous_container_command():
    service = SmartApprovalPolicyService(db=_FakeDb(_policy()))

    assert (
        service.should_auto_approve(
            "run_os_task",
            tool_input={"command": "docker run --privileged -it ubuntu bash"},
        )
        is False
    )


def test_does_not_auto_approve_podman_root_mount():
    service = SmartApprovalPolicyService(db=_FakeDb(_policy()))

    assert (
        service.should_auto_approve(
            "run_os_task",
            tool_input={"command": "podman run -v /:/host ubuntu"},
        )
        is False
    )


def test_auto_approves_safe_container_command():
    service = SmartApprovalPolicyService(db=_FakeDb(_policy()))

    assert (
        service.should_auto_approve(
            "run_os_task",
            tool_input={"command": "docker ps"},
        )
        is True
    )


def test_contains_dangerous_container_command():
    assert SmartApprovalPolicyService.contains_dangerous_container_command(
        "docker run --network host nginx"
    ) is True
    assert SmartApprovalPolicyService.contains_dangerous_container_command(
        "podman exec --cap-add=ALL app sh"
    ) is True
    assert SmartApprovalPolicyService.contains_dangerous_container_command(
        "docker run -p 8080:80 nginx"
    ) is False


class _CapturingQuery:
    """记录 filter 条件，用于断言匹配列（既有 stub 不解析谓词，无法覆盖匹配 bug）。"""

    def __init__(self, policy):
        self._policy = policy
        self.filters = []

    def filter(self, *args, **kwargs):
        self.filters.extend(args)
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._policy


def test_policy_matching_covers_tool_id_column():
    """策略匹配必须同时覆盖 tool_id 列。

    管理端建策略时 tool_name 存**显示名**（如「高德天气查询」）、tool_id 存工具代码
    （gaode_weather），而运行时传入的永远是工具代码。历史缺陷：只比 tool_name →
    高风险工具（英文代码名）的策略永不命中，管理员配的「免确认」形同虚设
    （实测：should_auto_approve('gaode_weather') = False，用显示名查才为 True）。
    """
    policy = _policy(tool_name="隔离沙箱代码执行", tool_id="execute_code")
    query = _CapturingQuery(policy)
    service = SmartApprovalPolicyService(
        db=SimpleNamespace(session=SimpleNamespace(query=lambda _model: query))
    )

    assert service.should_auto_approve("execute_code") is True

    rendered = " ".join(str(condition) for condition in query.filters)
    assert "tool_name" in rendered
    assert "tool_id" in rendered
