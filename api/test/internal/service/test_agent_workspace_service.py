"""会员常驻工作区：服务层、调度器与工具契约（P1，2026-12-10）。

覆盖四类风险：

1. **会员校验不可绕过**：服务层二次校验（不信任 Agent/工具传参）；
   `members_only=False` 时放行（运营活动期）。
2. **调度正确性**：粘性（卷在某机就回某机）、容量满拒绝、offline 机不分配。
3. **状态机与回收**：stopped 唤醒、error 重建、空闲 stop、沉睡 destroy 保留卷。
4. **断链守卫**：Celery 任务已注册且 beat 有派发点、admin 路由已注册、
   providers.yaml 已登记、工具工厂能被 `build_builtin_tool` 实例化。

测试用真实 DB（与项目其他服务测试同口径），daemon 用替身（网络调用不该进单测）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class _FakeClient:
    """daemon 替身：记录调用，返回可预期的结果。"""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fail_create = False
        self.fail_exec = False
        self.running = True

    def create_workspace(self, **kwargs):
        self.calls.append(("create", kwargs))
        if self.fail_create:
            from internal.service.agent_host_client import AgentHostError

            raise AgentHostError("模拟工作机拒绝", error_code="host_error")
        self.running = True  # create 语义 = 确保容器在跑（stop 后重建也一样）
        return {
            "container_id": "c" * 64,
            "container_name": "aw-" + str(kwargs.get("workspace_id", ""))[:32],
            "running": self.running,
            "created": True,
            "runtime": "runsc",
        }

    def start(self, workspace_id):
        self.calls.append(("start", {"workspace_id": workspace_id}))
        self.running = True
        return {"running": True, "wake_ms": 400}

    def stop(self, workspace_id):
        self.calls.append(("stop", {"workspace_id": workspace_id}))
        self.running = False
        return {"stopped": True}

    def destroy(self, workspace_id, *, purge_volume=False):
        self.calls.append(("destroy", {"workspace_id": workspace_id, "purge": purge_volume}))
        self.running = False
        return {"destroyed": True, "volume_purged": purge_volume}

    def exec(self, *, workspace_id, command, timeout_seconds=60, workdir=""):
        self.calls.append(
            ("exec", {"command": command, "timeout_seconds": timeout_seconds,
                      "workdir": workdir})
        )
        if self.fail_exec:
            from internal.service.agent_host_client import AgentHostError

            raise AgentHostError("模拟命令失败", error_code="host_error")
        return {
            "exit_code": 0,
            "stdout": "ok\n",
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "duration_ms": 12,
            "note": "",
        }

    def self_status(self):
        self.calls.append(("self_status", {}))
        return {
            "ok": True,
            "hostname": "fake-host",
            "runtime": "runsc",
            "runtime_degraded": False,
            "assigned_count": 0,
            "container_count": 0,
        }


def _config(**overrides) -> dict:
    """固定的 admin 配置（服务通过 config_provider 注入，避开 30s 缓存）。"""
    from internal.service.global_control_config_service import DEFAULT_CONFIGS

    cfg = dict(DEFAULT_CONFIGS["agent_workspace"])
    cfg.update(
        {
            "enabled": True,
            "members_only": True,
            "vcpu": 1,
            "mem_mb": 1024,
            "disk_gb": 10,
            "idle_stop_minutes": 30,
            "dormant_destroy_days": 30,
        }
    )
    cfg.update(overrides)
    return cfg


@pytest.fixture()
def tracker():
    """记录测试创建的行，结束时定向清理（不重置库）。"""
    from internal.extension.database_extension import db
    from internal.model.agent_workspace import AgentHost, AgentWorkspace

    created: dict[str, list] = {"hosts": [], "accounts": []}
    yield created
    session = db.session
    try:
        if created["accounts"]:
            session.query(AgentWorkspace).filter(
                AgentWorkspace.account_id.in_(created["accounts"])
            ).delete(synchronize_session=False)
        if created["hosts"]:
            session.query(AgentHost).filter(
                AgentHost.id.in_(created["hosts"])
            ).delete(synchronize_session=False)
        session.commit()
    except Exception:
        session.rollback()
        raise


def _make_host(tracker, *, status="healthy", max_containers=4, count=0, enabled=True):
    from internal.extension.database_extension import db
    from internal.model.agent_workspace import AgentHost
    from internal.service.tool_credential_encryptor import encrypt_value

    now = _utcnow()
    host = AgentHost(
        name="test-host",
        endpoint=f"http://127.0.0.1:1/{uuid.uuid4().hex[:8]}",
        region="",
        auth_token=encrypt_value("test-token"),
        max_containers=max_containers,
        container_count=count,
        status=status,
        enabled=enabled,
        last_heartbeat_at=now,
        created_at=now,
        updated_at=now,
    )
    db.session.add(host)
    db.session.commit()
    tracker["hosts"].append(host.id)
    return host


def _service_with_fake(monkeypatch, *, config=None):
    from internal.service.agent_workspace_service import AgentWorkspaceService
    from internal.service.workspace_scheduler import WorkspaceScheduler

    fake = _FakeClient()
    scheduler = WorkspaceScheduler()
    monkeypatch.setattr(scheduler, "client_for", lambda host: fake)
    cfg = config if config is not None else _config()
    return AgentWorkspaceService(
        scheduler=scheduler, config_provider=lambda: dict(cfg)
    ), fake


def _allow_member(monkeypatch, value=True):
    import internal.service.membership_resolver as resolver

    monkeypatch.setattr(resolver, "has_active_membership", lambda *a, **k: value)


# ---------------------------------------------------------------------------
# 1. 会员校验
# ---------------------------------------------------------------------------
class TestMembershipGate:
    def test_non_member_rejected(self, monkeypatch, tracker):
        _allow_member(monkeypatch, False)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        from internal.service.agent_workspace_service import WorkspaceMembershipRequired

        with pytest.raises(WorkspaceMembershipRequired):
            svc.ensure_workspace(account)
        assert fake.calls == [], "非会员被拒绝时不该调用工作机"

    def test_member_allowed(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        info = svc.ensure_workspace(account)
        assert info["status"] == "running"
        assert fake.calls and fake.calls[0][0] == "create"

    def test_members_only_false_allows_non_member(self, monkeypatch, tracker):
        _allow_member(monkeypatch, False)
        _make_host(tracker)
        svc, fake = _service_with_fake(
            monkeypatch, config=_config(members_only=False)
        )
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        info = svc.ensure_workspace(account)
        assert info["status"] == "running"

    def test_disabled_rejected(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        svc, _ = _service_with_fake(monkeypatch, config=_config(enabled=False))

        from internal.service.agent_workspace_service import WorkspaceDisabled

        with pytest.raises(WorkspaceDisabled):
            svc.ensure_workspace(uuid.uuid4())


# ---------------------------------------------------------------------------
# 2. 调度
# ---------------------------------------------------------------------------
class TestScheduler:
    def test_sticky_host_preferred(self, monkeypatch, tracker):
        """已有 placement 时，即使别处更空闲也必须回原机（卷在那台机器上）。"""
        _allow_member(monkeypatch, True)
        _make_host(tracker, count=1)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        svc.ensure_workspace(account)
        from internal.model.agent_workspace import AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        original_host_id = row.host_id
        assert original_host_id is not None

        # 用户休眠后，另加一台完全空闲的机器（count=0，负载更低）
        svc.stop(account)
        _make_host(tracker, count=0)

        info = svc.ensure_workspace(account)
        svc.session.refresh(row)
        assert str(row.host_id) == str(original_host_id), (
            "已有 placement 应回原机（卷在那里）"
        )
        assert info["status"] == "running"

    def test_full_host_not_assigned(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker, max_containers=1, count=1)
        svc, _ = _service_with_fake(monkeypatch)

        from internal.service.workspace_scheduler import WorkspaceCapacityError

        with pytest.raises((WorkspaceCapacityError, Exception)) as exc:
            svc.ensure_workspace(uuid.uuid4())
        assert "容量" in str(exc.value)

    def test_offline_host_not_assigned(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker, status="offline")
        svc, _ = _service_with_fake(monkeypatch)

        from internal.service.workspace_scheduler import WorkspaceCapacityError

        with pytest.raises((WorkspaceCapacityError, Exception)) as exc:
            svc.ensure_workspace(uuid.uuid4())
        assert "容量" in str(exc.value)

    def test_offline_sticky_host_raises_instead_of_moving(self, monkeypatch, tracker):
        """卷在原机：粘性机不可用必须报错，不能静默换机建空容器。

        2026-12-10 分机实测暴露：C 机 daemon 挂掉后，绑 C 的账号被静默迁到 A
        新建容器——用户的 /work 文件留在 C 上，界面上却「正常运行」。
        """
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        svc.ensure_workspace(account)

        from internal.model.agent_workspace import AgentHost, AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        original_host_id = row.host_id
        svc.stop(account)

        # 原机故障，同时新增一台完全空闲的机器（诱惑换机）
        original_host = (
            svc.session.query(AgentHost)
            .filter(AgentHost.id == original_host_id)
            .one()
        )
        original_host.status = "offline"
        svc.session.commit()
        _make_host(tracker, count=0)
        fake.calls.clear()

        from internal.service.agent_workspace_service import WorkspaceError

        with pytest.raises(WorkspaceError) as exc:
            svc.ensure_workspace(account)
        assert "不可用" in str(exc.value)
        assert not any(c[0] == "create" for c in fake.calls), (
            "粘性机不可用时不得在新机器上创建容器（会把用户文件留在旧机）"
        )
        svc.session.refresh(row)
        assert str(row.host_id) == str(original_host_id), "host_id 不能被改写"

    def test_running_but_host_offline_raises(self, monkeypatch, tracker):
        """DB 的 running 会过期：机器刚挂时 row 仍是 running，不能直接返回成功。"""
        _allow_member(monkeypatch, True)
        host = _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        svc.ensure_workspace(account)

        from internal.model.agent_workspace import AgentHost

        db_host = (
            svc.session.query(AgentHost).filter(AgentHost.id == host.id).one()
        )
        db_host.status = "offline"
        svc.session.commit()
        fake.calls.clear()

        from internal.service.agent_workspace_service import WorkspaceError

        with pytest.raises(WorkspaceError) as exc:
            svc.ensure_workspace(account)
        assert "不可用" in str(exc.value)
        assert not any(c[0] == "create" for c in fake.calls), (
            "机器离线时不能新建容器（会换机丢文件）"
        )

    def test_missing_sticky_host_row_raises(self, monkeypatch, tracker):
        """管理员删掉 host 行：同样报错，不换机。"""
        _allow_member(monkeypatch, True)
        host = _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        svc.ensure_workspace(account)
        svc.stop(account)

        from internal.model.agent_workspace import AgentHost, AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        # 模拟 host 行被外部删除（tracker 里去掉，避免重复清理）
        svc.session.query(AgentHost).filter(AgentHost.id == host.id).delete()
        svc.session.commit()
        tracker["hosts"].remove(host.id)
        fake.calls.clear()

        from internal.service.agent_workspace_service import WorkspaceError

        with pytest.raises(WorkspaceError) as exc:
            svc.ensure_workspace(account)
        assert "丢失" in str(exc.value)
        assert not any(c[0] == "create" for c in fake.calls)

    def test_create_failure_marks_error(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        fake.fail_create = True
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        from internal.model.agent_workspace import AgentWorkspace
        from internal.service.agent_workspace_service import WorkspaceError

        with pytest.raises(WorkspaceError):
            svc.ensure_workspace(account)
        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        assert row.status == "error"
        assert "模拟" in row.last_error

    def test_retry_after_error_succeeds(self, monkeypatch, tracker):
        """error 后下次 ensure 自动重建（daemon create 幂等）。"""
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        from internal.service.agent_workspace_service import WorkspaceError

        fake.fail_create = True
        with pytest.raises(WorkspaceError):
            svc.ensure_workspace(account)
        fake.fail_create = False
        info = svc.ensure_workspace(account)
        assert info["status"] == "running"


# ---------------------------------------------------------------------------
# 3. 执行与生命周期
# ---------------------------------------------------------------------------
class TestExecAndLifecycle:
    def _ready(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        return svc, fake, account

    def test_exec_passes_command_and_updates_activity(self, monkeypatch, tracker):
        svc, fake, account = self._ready(monkeypatch, tracker)
        result = svc.exec(account, command="ls -la /work", timeout_seconds=45)
        assert result["exit_code"] == 0
        assert any(c[0] == "exec" for c in fake.calls)
        exec_call = [c for c in fake.calls if c[0] == "exec"][-1][1]
        assert exec_call["command"] == "ls -la /work"
        assert exec_call["timeout_seconds"] == 45

        from internal.model.agent_workspace import AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        assert row.last_active_at is not None

    def test_empty_command_rejected(self, monkeypatch, tracker):
        svc, _, account = self._ready(monkeypatch, tracker)
        from internal.service.agent_workspace_service import WorkspaceError

        with pytest.raises(WorkspaceError):
            svc.exec(account, command="   ")

    def test_stop_then_exec_wakes(self, monkeypatch, tracker):
        svc, fake, account = self._ready(monkeypatch, tracker)
        svc.ensure_workspace(account)
        svc.stop(account)
        svc.exec(account, command="echo hi")
        names = [c[0] for c in fake.calls]
        assert "stop" in names and names.count("create") >= 2, (
            "stop 后再 exec 必须重新 create/start 唤醒"
        )

    def test_destroy_keeps_volume_by_default(self, monkeypatch, tracker):
        svc, fake, account = self._ready(monkeypatch, tracker)
        svc.ensure_workspace(account)
        result = svc.destroy(account)
        assert result["status"] == "destroyed"
        assert result["volume_purged"] is False
        destroy_call = [c for c in fake.calls if c[0] == "destroy"][-1][1]
        assert destroy_call["purge"] is False

    def test_status_without_workspace(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        svc, _ = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        status = svc.status(account)
        assert status["has_workspace"] is False
        assert status["enabled"] is True


# ---------------------------------------------------------------------------
# 4. 空闲/沉睡回收
# ---------------------------------------------------------------------------
class TestReclaim:
    def test_idle_stop(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(
            monkeypatch, config=_config(idle_stop_minutes=1)
        )
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        svc.ensure_workspace(account)

        from internal.model.agent_workspace import AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        row.last_active_at = _utcnow() - timedelta(minutes=10)
        svc.session.commit()

        result = svc.stop_idle_workspaces()
        assert result["stopped"] >= 1
        svc.session.refresh(row)
        assert row.status == "stopped"

    def test_dormant_destroy_keeps_volume(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, fake = _service_with_fake(
            monkeypatch, config=_config(dormant_destroy_days=1)
        )
        account = uuid.uuid4()
        tracker["accounts"].append(account)
        svc.ensure_workspace(account)
        svc.stop(account)

        from internal.model.agent_workspace import AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        row.last_active_at = _utcnow() - timedelta(days=5)
        svc.session.commit()

        result = svc.destroy_dormant_workspaces()
        assert result["destroyed"] >= 1
        destroy_call = [c for c in fake.calls if c[0] == "destroy"][-1][1]
        assert destroy_call["purge"] is False, "沉睡回收必须保留卷（会员可恢复）"

    def test_capacity_error_does_not_leave_provisioning(self, monkeypatch, tracker):
        """容量满时新行必须收敛为 error，不能永远「准备中」（实测残留 3 条）。"""
        _allow_member(monkeypatch, True)
        _make_host(tracker, max_containers=1, count=1)  # 已满
        svc, _ = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        from internal.service.agent_workspace_service import WorkspaceError

        with pytest.raises(WorkspaceError):
            svc.ensure_workspace(account)

        from internal.model.agent_workspace import AgentWorkspace

        row = (
            svc.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account)
            .one()
        )
        assert row.status == "error"
        assert "容量" in row.last_error

    def test_stale_provisioning_reaped(self, monkeypatch, tracker):
        """进程崩溃留下的 provisioning 行由回收收敛为 error（可读原因）。"""
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, _ = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        from internal.model.agent_workspace import AgentWorkspace

        now = _utcnow()
        row = AgentWorkspace(
            account_id=account,
            status="provisioning",
            vcpu=1,
            mem_mb=512,
            disk_gb=1,
            workdir="/work",
            created_at=now - timedelta(hours=1),
            updated_at=now - timedelta(hours=1),
        )
        svc.session.add(row)
        svc.session.commit()

        reaped = svc._reap_stale_provisioning(minutes=15)
        svc.session.refresh(row)
        assert reaped >= 1
        assert row.status == "error"
        assert "超时" in row.last_error

    def test_fresh_provisioning_not_reaped(self, monkeypatch, tracker):
        _allow_member(monkeypatch, True)
        _make_host(tracker)
        svc, _ = _service_with_fake(monkeypatch)
        account = uuid.uuid4()
        tracker["accounts"].append(account)

        from internal.model.agent_workspace import AgentWorkspace

        now = _utcnow()
        row = AgentWorkspace(
            account_id=account,
            status="provisioning",
            vcpu=1,
            mem_mb=512,
            disk_gb=1,
            workdir="/work",
            created_at=now,
            updated_at=now,
        )
        svc.session.add(row)
        svc.session.commit()

        svc._reap_stale_provisioning(minutes=15)
        svc.session.refresh(row)
        assert row.status == "provisioning"

    def test_disabled_reclaim_is_noop(self, monkeypatch):
        svc, fake = _service_with_fake(monkeypatch, config=_config(enabled=False))
        assert svc.stop_idle_workspaces()["skipped"] == "disabled"
        assert svc.destroy_dormant_workspaces()["skipped"] == "disabled"
        assert fake.calls == []


# ---------------------------------------------------------------------------
# 5. 断链守卫
# ---------------------------------------------------------------------------
class TestWiring:
    def test_celery_modules_and_beat(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        source = (root / "app" / "http" / "celery_app.py").read_text(encoding="utf-8")
        assert '"internal.task.agent_workspace_tasks"' in source, "Celery 任务模块未注册"
        for task in (
            "refresh_agent_hosts",
            "stop_idle_agent_workspaces",
            "destroy_dormant_agent_workspaces",
        ):
            assert task in source, f"beat 缺少派发点：{task}"

    def test_admin_routes_have_global_permission_mapping(self):
        """全局 RBAC 门禁 fail-closed：新 admin 路由漏登记映射会永远 403。

        2026-12-10 实测踩到：路由已注册、权限点已落库，但
        `support._admin_route_permission` 没有 `/admin/agent-hosts` 分支 → 403
        「无权限访问该管理接口」。
        """
        from app.http import support

        cases = [
            ("GET", "/admin/agent-hosts", "agent_host:read"),
            ("POST", "/admin/agent-hosts", "agent_host:manage"),
            ("PATCH", "/admin/agent-hosts/abc", "agent_host:manage"),
            ("DELETE", "/admin/agent-hosts/abc", "agent_host:manage"),
            ("POST", "/admin/agent-hosts/abc/probe", "agent_host:manage"),
            ("POST", "/admin/agent-hosts/probe-all", "agent_host:manage"),
            ("GET", "/admin/agent-workspaces", "agent_host:read"),
            ("POST", "/admin/agent-workspaces/abc/stop", "agent_host:manage"),
            ("POST", "/admin/agent-workspaces/abc/destroy", "agent_host:manage"),
        ]
        for method, path, expected in cases:
            assert support._admin_route_permission(method, path) == expected, (
                f"{method} {path} 的全局权限映射缺失/错误——全局门禁会 fail-closed 成 403"
            )

    def test_admin_routes_registered(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        source = (root / "app" / "http" / "asgi_app.py").read_text(encoding="utf-8")
        assert "_register_admin_agent_host_routes(quart_app)" in source, (
            "admin 工作机路由未注册（路由函数写了但没人调用 = 断链）"
        )

    def test_provider_yaml_registered(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        providers = (
            root
            / "internal"
            / "core"
            / "tools"
            / "builtin_tools"
            / "providers"
            / "providers.yaml"
        ).read_text(encoding="utf-8")
        assert "- name: host_workspace" in providers

    def test_tool_instantiates_via_build_entry(self):
        """工具必须能被统一入口实例化（否则装配点静默拿不到）。"""
        from internal.core.tools.builtin_tools.providers.builtin_provider_manager import (
            build_builtin_tool,
        )
        from internal.core.tools.builtin_tools.providers.host_workspace import (
            host_workspace,
        )

        tool = build_builtin_tool(host_workspace, account_id=str(uuid.uuid4()))
        # 计费包装后仍应保留 name（wrap_builtin_tool 不改名）
        assert getattr(tool, "name", "") == "host_workspace"
        assert getattr(tool, "account_id", "") != ""

    def test_read_actions_exempt_from_confirmation(self):
        from internal.core.agent.entities.tool_policy_entity import ToolPolicy

        policy = ToolPolicy()
        for action in ("status", "read_file", "list_files"):
            assert policy.requires_confirmation(
                "host_workspace", {"action": action}
            ) is False, f"{action} 是只读动作，不该弹确认卡"
        for action in ("exec", "write_file"):
            assert policy.requires_confirmation(
                "host_workspace", {"action": action}
            ) is True, f"{action} 会改容器状态，应进确认链路"

    def test_worker_policy_not_front_desk_capped(self):
        from internal.core.agent.tool_runtime import resolve_tool_policy

        from internal.core.tools.builtin_tools.providers.host_workspace.host_workspace import (
            HostWorkspaceTool,
        )

        policy = resolve_tool_policy(HostWorkspaceTool())
        assert policy.execution_mode == "worker"
        assert policy.timeout_ms >= 600_000, (
            "exec 允许 600s，工具预算不得低于它（否则长命令被 120s 硬顶误杀）"
        )


# ---------------------------------------------------------------------------
# 6. 工具层
# ---------------------------------------------------------------------------
class TestToolLayer:
    def test_abs_path_rejects_relative_and_traversal(self):
        from internal.core.tools.builtin_tools.providers.host_workspace.host_workspace import (
            _abs_path,
        )

        assert _abs_path("/work/a.txt") == "/work/a.txt"
        assert _abs_path("a.txt") == ""
        assert _abs_path("/work/../etc/passwd") == ""

    def test_shell_quote_escapes_single_quote(self):
        from internal.core.tools.builtin_tools.providers.host_workspace.host_workspace import (
            _sh,
        )

        assert _sh("a'b") == "'a'\\''b'"

    def test_write_file_uses_base64_and_verifies(self, monkeypatch):
        from internal.core.tools.builtin_tools.providers.host_workspace import (
            host_workspace,
        )
        from internal.service.agent_workspace_service import AgentWorkspaceService

        captured = {}

        def fake_exec(self, account_id, *, command, timeout_seconds=60, workdir=""):
            captured["command"] = command
            return {"exit_code": 0, "stdout": "5\n", "stderr": "", "timed_out": False}

        monkeypatch.setattr(AgentWorkspaceService, "exec", fake_exec)
        tool = host_workspace(account_id=str(uuid.uuid4()))
        result = tool._run(action="write_file", path="/work/a.txt", content="hello")
        import json

        data = json.loads(result)
        assert data["ok"] is True
        assert "base64 -d" in captured["command"]
        assert "/work/a.txt" in captured["command"]

    def test_status_does_not_wake(self, monkeypatch):
        from internal.core.tools.builtin_tools.providers.host_workspace import (
            host_workspace,
        )
        from internal.service.agent_workspace_service import AgentWorkspaceService

        called = {"exec": 0}

        def fake_exec(self, *a, **k):
            called["exec"] += 1
            return {"exit_code": 0, "stdout": "", "timed_out": False}

        monkeypatch.setattr(AgentWorkspaceService, "exec", fake_exec)
        monkeypatch.setattr(
            AgentWorkspaceService,
            "status",
            lambda self, account_id: {"has_workspace": False},
        )
        tool = host_workspace(account_id=str(uuid.uuid4()))
        import json

        data = json.loads(tool._run(action="status"))
        assert data["has_workspace"] is False
        assert called["exec"] == 0, "status 不该触发任何命令执行"

    def test_membership_error_is_actionable(self, monkeypatch):
        from internal.core.tools.builtin_tools.providers.host_workspace import (
            host_workspace,
        )
        from internal.service.agent_workspace_service import (
            AgentWorkspaceService,
            WorkspaceMembershipRequired,
        )

        def raise_member(self, *a, **k):
            raise WorkspaceMembershipRequired("常驻工作区仅对会员开放")

        monkeypatch.setattr(AgentWorkspaceService, "exec", raise_member)
        tool = host_workspace(account_id=str(uuid.uuid4()))
        import json

        data = json.loads(tool._run(action="exec", command="ls"))
        assert data["ok"] is False
        assert data["error_code"] == "membership_required"
        assert "execute_code" in data["hint"], (
            "必须告诉模型降级方案（非会员改走一次性沙箱），否则它会反复重试"
        )
