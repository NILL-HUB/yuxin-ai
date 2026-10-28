"""阶段 0：管理端应用发布入口与禁止伪发布。"""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import FailException, ValidateErrorException
from internal.model import Account
from internal.model.app import App
from internal.service.admin_app_service import AdminAppService
from internal.service.app_service import AppService


class _QueryStub:
    def __init__(self, result):
        self._result = result

    def get(self, _pk):
        return self._result

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def offset(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def all(self):
        if self._result is None:
            return []
        return self._result if isinstance(self._result, list) else [self._result]

    def one_or_none(self):
        return self._result


class _SessionStub:
    def __init__(self, app, account=None):
        self._app = app
        self._account = account
        self.committed = False

    def query(self, model, *args, **kwargs):
        # 兼容 SQLAlchemy 2.x 的列级投影查询（query(Model.col, ...).all()）；
        # 本组用例不关心创建者名字，返回空行即可
        if args:
            return _QueryStub([])
        if model is Account:
            return _QueryStub(self._account)
        return _QueryStub(self._app)

    def commit(self):
        self.committed = True


@contextmanager
def _auto_commit():
    yield


def _app(account_id=None):
    app = App()
    app.id = uuid4()
    app.name = "报表助手"
    app.account_id = account_id
    app.status = "draft"
    app.is_public = False
    app.is_system = False
    return app


def _app_service(app, account=None):
    db = SimpleNamespace(
        session=_SessionStub(app, account),
        auto_commit=lambda: _auto_commit(),
    )
    service = AppService.__new__(AppService)
    service.db = db
    return service


# ── A. 管理端发布 ────────────────────────────────────────────────


def test_publish_for_admin_supports_platform_app(monkeypatch):
    """平台级资源（account_id 为空）走应用对象发布，不依赖归属账号。"""
    app = _app(account_id=None)
    service = _app_service(app)
    service.app_config_service = SimpleNamespace(
        get_draft_app_config=lambda _app, persist_changes=True: {"preset_prompt": "x"}
    )
    captured = {}

    def _publish(_self, app_arg, draft_arg, *, share_to_square):
        captured.update({"app": app_arg, "draft": draft_arg, "share": share_to_square})
        return SimpleNamespace(
            id=app_arg.id,
            status="published",
            is_public=False,
            app_config_id=uuid4(),
        )

    audit = []
    monkeypatch.setattr(AppService, "_publish_app_draft", _publish)
    monkeypatch.setattr(
        "internal.service.audit_log_service.AuditLogService.record",
        lambda _self, **kwargs: audit.append(kwargs),
    )

    result = service.publish_draft_app_config_for_admin(app.id)

    assert result.status == "published"
    assert captured["share"] is False
    assert captured["draft"] == {"preset_prompt": "x"}
    assert audit and audit[0]["action"] == "app_publish"


def test_publish_for_admin_delegates_and_defaults_private(monkeypatch):
    owner_id = uuid4()
    app = _app(account_id=owner_id)
    account = SimpleNamespace(id=owner_id)
    service = _app_service(app, account)
    captured = {}

    def _publish(_self, app_id, account_arg, *, share_to_square=True):
        captured.update({"app_id": app_id, "account": account_arg, "share": share_to_square})
        return SimpleNamespace(
            id=app_id,
            status="published",
            is_public=False,
            app_config_id=uuid4(),
        )

    audit = []
    monkeypatch.setattr(AppService, "publish_draft_app_config", _publish)
    monkeypatch.setattr(
        "internal.service.audit_log_service.AuditLogService.record",
        lambda _self, **kwargs: audit.append(kwargs),
    )

    result = service.publish_draft_app_config_for_admin(app.id, admin_user_id="admin-1")

    assert result.status == "published"
    assert captured["share"] is False
    assert captured["account"] is account
    assert audit and audit[0]["action"] == "app_publish"
    assert audit[0]["resource_id"] == str(app.id)


def test_publish_for_admin_can_share_to_square(monkeypatch):
    owner_id = uuid4()
    app = _app(account_id=owner_id)
    account = SimpleNamespace(id=owner_id)
    service = _app_service(app, account)
    captured = {}

    def _publish(_self, app_id, account_arg, *, share_to_square=True):
        captured["share"] = share_to_square
        return SimpleNamespace(id=app_id, status="published", is_public=True, app_config_id=uuid4())

    monkeypatch.setattr(AppService, "publish_draft_app_config", _publish)
    monkeypatch.setattr(
        "internal.service.audit_log_service.AuditLogService.record",
        lambda _self, **_kwargs: None,
    )

    service.publish_draft_app_config_for_admin(app.id, share_to_square=True)

    assert captured["share"] is True


# ── 平台级草稿读写（自动创建/进化依赖）──────────────────────────


def test_get_draft_config_for_admin_supports_platform_app():
    app = _app(account_id=None)
    service = _app_service(app)
    captured = {}

    def _get(app_arg, persist_changes=True):
        captured.update({"app": app_arg, "persist": persist_changes})
        return {"preset_prompt": "平台配置"}

    service.app_config_service = SimpleNamespace(get_draft_app_config=_get)

    result = service.get_draft_app_config_for_admin(app.id)

    assert result == {"preset_prompt": "平台配置"}
    assert captured["app"] is app
    assert captured["persist"] is False


def test_update_draft_config_for_admin_supports_platform_app(monkeypatch):
    app = _app(account_id=None)
    service = _app_service(app)
    captured = {}

    monkeypatch.setattr(
        service,
        "_validate_draft_app_config",
        lambda draft, account, app_id: {**draft, "validated": account is None},
    )
    monkeypatch.setattr(
        service,
        "_apply_draft_app_config",
        lambda app_arg, draft: captured.update({"app": app_arg, "draft": draft}) or "record",
    )

    result = service.update_draft_app_config_for_admin(app.id, {"preset_prompt": "y"})

    assert result == "record"
    assert captured["app"] is app
    assert captured["draft"] == {"preset_prompt": "y", "validated": True}


# ── 免审批进化（P1-D）────────────────────────────────────────────


def test_evolve_rejects_user_owned_app():
    app = _app(account_id=uuid4())
    app.status = "published"
    service = _app_service(app)

    with pytest.raises(FailException):
        service.evolve_platform_agent(app.id, patch={"preset_prompt": "x"})


def test_evolve_rejects_unpublished_platform_app():
    app = _app(account_id=None)
    app.status = "draft"
    service = _app_service(app)

    with pytest.raises(FailException):
        service.evolve_platform_agent(app.id, patch={"preset_prompt": "x"})


def test_evolve_rejects_empty_patch():
    app = _app(account_id=None)
    app.status = "published"
    service = _app_service(app)

    with pytest.raises(ValidateErrorException):
        service.evolve_platform_agent(app.id, patch={"unknown_field": 1})


def test_evolve_blocks_when_quality_gate_fails(monkeypatch):
    app = _app(account_id=None)
    app.status = "published"
    service = _app_service(app)

    monkeypatch.setattr(
        "internal.service.quality_insight_service.QualityInsightService.agent_health",
        lambda _self, **_kwargs: {"low_sample": False, "degraded": True},
    )
    monkeypatch.setattr(
        AppService, "_audit_agent_evolution", staticmethod(lambda *_a, **_k: None)
    )

    result = service.evolve_platform_agent(app.id, patch={"preset_prompt": "x"})

    assert result["published"] is False
    assert result["blocked"] is True


def test_evolve_publishes_when_gate_passes(monkeypatch):
    app = _app(account_id=None)
    app.status = "published"
    app.agent_metadata = {}
    service = _app_service(app)
    service.app_config_service = SimpleNamespace(
        get_draft_app_config=lambda _app, persist_changes=True: {"preset_prompt": "x"}
    )
    captured = {"draft": None}

    monkeypatch.setattr(
        "internal.service.quality_insight_service.QualityInsightService.agent_health",
        lambda _self, **_kwargs: {"low_sample": True, "degraded": False},
    )
    monkeypatch.setattr(
        service,
        "_validate_draft_app_config",
        lambda draft, account, app_id: draft,
    )
    monkeypatch.setattr(
        service,
        "_apply_draft_app_config",
        lambda app_arg, draft: captured.update({"draft": draft}),
    )
    monkeypatch.setattr(
        AppService,
        "_publish_app_draft",
        lambda _self, app_arg, draft, *, share_to_square: SimpleNamespace(status="published"),
    )
    monkeypatch.setattr(
        AppService, "_audit_agent_evolution", staticmethod(lambda *_a, **_k: None)
    )

    result = service.evolve_platform_agent(app.id, patch={"preset_prompt": "新提示词"})

    assert result["published"] is True
    assert captured["draft"] == {"preset_prompt": "新提示词"}


# ── B. 禁止伪发布 ────────────────────────────────────────────────


def test_admin_update_rejects_direct_publish():
    app = _app(account_id=uuid4())
    service = AdminAppService(session=_SessionStub(app))

    with pytest.raises(FailException):
        service.update_app(app.id, status="published")

    assert app.status == "draft"


def test_admin_update_allows_idempotent_published():
    app = _app(account_id=uuid4())
    app.status = "published"
    service = AdminAppService(session=_SessionStub(app))

    service.update_app(app.id, status="published")

    assert app.status == "published"


def test_admin_update_still_allows_offline_and_metadata():
    app = _app(account_id=uuid4())
    service = AdminAppService(session=_SessionStub(app))

    service.update_app(app.id, status="offline", agent_metadata={"capabilities": ["data"]})

    assert app.status == "offline"
    assert app.agent_metadata["capabilities"] == ["data"]
