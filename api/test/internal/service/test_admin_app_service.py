from datetime import datetime
from uuid import uuid4

from internal.entity.agent_entity import DEFAULT_AGENT_METADATA
from internal.model.app import App
from internal.service.admin_app_service import AdminAppService


class _QueryStub:
    def __init__(self, *, one_or_none_result=None):
        self._one_or_none_result = one_or_none_result

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return []


class _SessionStub:
    def __init__(self, app):
        self.app = app
        self.committed = False

    def query(self, *_args, **_kwargs):
        return _QueryStub(one_or_none_result=self.app)

    def commit(self):
        self.committed = True


def _app(**kwargs):
    defaults = {
        "id": uuid4(),
        "account_id": uuid4(),
        "name": "配置 Agent",
        "icon": "🤖",
        "description": "可配置 Agent",
        "status": "published",
        "is_public": True,
        "agent_metadata": None,
        "published_at": datetime(2030, 1, 1, 0, 0, 0),
    }
    defaults.update(kwargs)
    return App(**defaults)


def test_update_app_should_normalize_phase2_agent_metadata_fields():
    app = _app()
    session = _SessionStub(app)
    service = AdminAppService(session=session)

    result = service.update_app(
        app.id,
        agent_metadata={
            "primary_pool": "customer_support",
            "secondary_pools": ["sales", "ops"],
            "capabilities": ["faq"],
            "task_types": ["customer_service"],
            "input_modalities": ["text", "image"],
            "output_modalities": ["text"],
            "risk_level": "unsafe",
            "model_tier": "standard",
            "model_id": "gpt-4.1",
            "key_policy": "tenant",
            "cost_level": "low",
            "routing_priority": -5,
            "allowed_tool_categories": ["knowledge"],
            "quality_score": 0.88,
            "success_rate": 2,
            "latency_p95": "1200",
            "max_context_tokens": "8192",
            "enabled": "false",
        },
    )

    assert session.committed is True
    assert app.agent_metadata == {
        **DEFAULT_AGENT_METADATA,
        "primary_pool": "customer_support",
        "secondary_pools": ["sales", "ops"],
        "capabilities": ["faq"],
        "task_types": ["customer_service"],
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        # 非法风险值 fail-closed 到最高档 high（不得降级为 safe 绕过风险过滤）
        "risk_level": "high",
        "model_tier": "standard",
        "model_id": "gpt-4.1",
        "key_policy": "tenant",
        "cost_level": "low",
        "routing_priority": 0,
        "allowed_tool_categories": ["knowledge"],
        "quality_score": 0.88,
        "success_rate": 1.0,
        "latency_p95": 1200,
        "max_context_tokens": 8192,
        "enabled": False,
    }
    assert result["agent_metadata"]["primary_pool"] == "customer_support"


class TestSystemAppProtection:
    def test_update_app_rejects_system_app(self):
        from internal.exception import FailException
        import pytest

        app = _app(is_system=True)
        service = AdminAppService(session=_SessionStub(app))

        with pytest.raises(FailException) as exc_info:
            service.update_app(app.id, status="offline")

        assert "系统内置" in str(exc_info.value)

    def test_offline_app_rejects_system_app(self):
        from internal.exception import FailException
        import pytest

        app = _app(is_system=True)
        service = AdminAppService(session=_SessionStub(app))

        with pytest.raises(FailException):
            service.offline_app(app.id)

    def test_batch_delete_reports_system_app_as_failed(self, monkeypatch):
        from internal.service.recycle_bin_service import RecycleBinService

        def _must_not_delete(self, **_kwargs):
            raise AssertionError("系统内置应用不得进入删除链路")

        monkeypatch.setattr(RecycleBinService, "delete_resource", _must_not_delete)

        app = _app(is_system=True)
        service = AdminAppService(session=_SessionStub(app))

        result = service.batch_delete_apps([app.id])

        assert result["succeeded"] == []
        assert result["failed"][0]["reason"] == "系统内置应用，禁止删除"

    def test_set_system_protection_toggles_and_writes_audit(self):
        app = _app(is_system=True)
        added = []

        class _AuditSession(_SessionStub):
            def add(self, item):
                added.append(item)

        session = _AuditSession(app)
        service = AdminAppService(session=session)

        result = service.set_system_protection(
            app.id, False, admin_user_id=uuid4(), reason="需要临时调整锚点应用"
        )

        assert result["is_system"] is False
        assert app.is_system is False
        assert session.committed is True
        assert len(added) == 1
        audit = added[0]
        assert audit.action == "app.system_protection.disable"
        assert "需要临时调整锚点应用" in audit.after_data["reason"]

    def test_set_system_protection_requires_reason(self):
        from internal.exception import FailException
        import pytest

        app = _app(is_system=True)
        service = AdminAppService(session=_SessionStub(app))

        with pytest.raises(FailException):
            service.set_system_protection(app.id, False, admin_user_id=uuid4(), reason="  ")

    def test_serialize_app_exposes_is_system(self):
        service = AdminAppService(session=_SessionStub(_app(is_system=True)))

        result = service.get_app(uuid4())

        assert result["is_system"] is True


class TestCreatorDisplay:
    def test_system_created_when_no_creator_info(self):
        service = AdminAppService(session=_SessionStub(None))
        app = _app(account_id=None, created_by_admin=None)

        name, kind = service._resolve_creator(app, {})

        assert (name, kind) == ("系统自动创建", "system")

    def test_admin_created_shows_admin_name(self):
        service = AdminAppService(session=_SessionStub(None))
        admin_id = uuid4()
        app = _app(account_id=None, created_by_admin=admin_id)

        name, kind = service._resolve_creator(
            app, {"admin_names": {str(admin_id): "超级管理员"}}
        )

        assert (name, kind) == ("超级管理员", "admin")

    def test_proposal_app_shows_approver_name(self):
        service = AdminAppService(session=_SessionStub(None))
        app = _app(account_id=None, created_by_admin=None)
        approver_id = uuid4()

        name, kind = service._resolve_creator(
            app,
            {
                "approvers": {str(app.id): approver_id},
                "admin_names": {str(approver_id): "审批管理员"},
            },
        )

        assert (name, kind) == ("审批管理员", "approver")

    def test_user_app_shows_account_name(self):
        service = AdminAppService(session=_SessionStub(None))
        account_id = uuid4()
        app = _app(account_id=account_id, created_by_admin=None)

        name, kind = service._resolve_creator(
            app, {"account_names": {str(account_id): "NILL"}}
        )

        assert (name, kind) == ("NILL", "user")
