"""应用图标服务的依赖装配测试。

回归锁（2026-10-12 实测缺陷）：`AppIconService` 曾是**唯一**未在 dataclass 中
声明 `db` 字段却使用 `self.db` / `self.get()` / `self.update()` 的服务——
`BaseService.db` 只是类注解（不是字段），injector 只按字段注解构造，于是
`self.db` 抛 `AttributeError`，`POST /admin/apps/<id>/published-config/
regenerate-web-app-token` 与 `/apps/<id>/regenerate-icon` 均 500。

本文件同时锁定两点：
1. 依赖装配：injector 必须给出非 None 的 `db`；
2. 行为：`regenerate_web_app_token` 真的能写库并返回 token。
"""
from uuid import uuid4

import pytest

from internal.entity.app_entity import AppStatus
from internal.exception import FailException
from internal.service.app_icon_service import AppIconService


class _StubSession:
    def __init__(self, app):
        self._app = app
        self.added = []

    def query(self, model):
        return self

    def get(self, primary_key):
        return self._app

    def add(self, instance):
        self.added.append(instance)


class _StubDB:
    def __init__(self, app=None):
        self.session = _StubSession(app)
        self.committed = 0

    def auto_commit(self):
        class _Ctx:
            def __init__(ctx, db):
                ctx.db = db

            def __enter__(ctx):
                return ctx.db

            def __exit__(ctx, *exc):
                ctx.db.committed += 1
                return False

        return _Ctx(self)


def _service(app=None):
    return AppIconService(
        db=_StubDB(app),
        icon_generator_service=object(),
    )


def test_dataclass_declares_db_field():
    """`db` 必须是 dataclass 字段，否则 injector 不注入。"""
    import dataclasses

    assert "db" in {f.name for f in dataclasses.fields(AppIconService)}


def test_injector_provides_db():
    """生产装配路径：injector 必须给出非 None 的 db（防再次漏声明）。"""
    from app.http.app import app as quart_app

    with quart_app.app_context():
        service = quart_app.injector.get(AppIconService)

    assert getattr(service, "db", None) is not None


def test_regenerate_web_app_token_persists_token():
    from types import SimpleNamespace

    app_record = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        status=AppStatus.PUBLISHED.value,
        token="",
    )
    account = SimpleNamespace(id=app_record.account_id)
    service = _service(app_record)

    token = service.regenerate_web_app_token(app_record.id, account)

    assert len(token) == 16
    assert app_record.token == token
    assert service.db.committed == 1


def test_regenerate_web_app_token_rejects_unpublished_app():
    from types import SimpleNamespace

    app_record = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        status=AppStatus.DRAFT.value,
        token="",
    )
    service = _service(app_record)

    with pytest.raises(FailException):
        service.regenerate_web_app_token(
            app_record.id, SimpleNamespace(id=app_record.account_id)
        )


def test_regenerate_web_app_token_for_admin_supports_platform_app():
    """平台级应用（account_id 为空）没有归属账号，管理端入口必须仍能重生成凭证。"""
    from types import SimpleNamespace

    app_record = SimpleNamespace(
        id=uuid4(),
        account_id=None,
        status=AppStatus.PUBLISHED.value,
        token="",
    )
    service = _service(app_record)

    token = service.regenerate_web_app_token_for_admin(app_record.id)

    assert len(token) == 16
    assert app_record.token == token
    assert service.db.committed == 1
