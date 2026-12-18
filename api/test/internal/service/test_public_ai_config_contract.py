"""公共 AI 配置保存契约：类型兼容 + 纯计费开关禁止绑定（2026-12-18）。"""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest


def _run_update(monkeypatch, record, model, payload):
    from internal.extension import database_extension
    from internal.lib import runtime_context
    from app.http import admin_routes_8

    class _Query:
        def filter_by(self, **_kwargs):
            return SimpleNamespace(first=lambda: record if _Query.model_cls is None else model)

    want = {"PublicAIFeatureConfig": record, "ResourcePoolConfig": model}

    def _query(cls):
        q = SimpleNamespace(filter_by=lambda **_kw: SimpleNamespace(first=lambda: want[cls.__name__]))
        return q

    fake_db = SimpleNamespace(
        session=SimpleNamespace(
            query=_query,
            commit=lambda: None,
            refresh=lambda _r: None,
        )
    )

    @contextmanager
    def _scope():
        yield

    monkeypatch.setattr(runtime_context, "app_session_scope", _scope)
    monkeypatch.setattr(database_extension, "db", fake_db)
    return admin_routes_8._update_public_ai_feature("feature_x", payload)


def _record(**overrides):
    base = dict(
        feature_key="feature_x",
        feature_category="chat",
        model_type="chat",
        model_config_id=None,
        enabled=True,
        fallback_tier="1",
        billable=True,
        extra_config={},
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_update_rejects_incompatible_model_type(monkeypatch):
    from internal.exception import ValidateErrorException

    model_id = str(uuid4())
    record = _record()
    model = SimpleNamespace(id=model_id, status="active", provider="p", model_name="img", model_type="image_generation")
    with pytest.raises(ValidateErrorException):
        _run_update(monkeypatch, record, model, {"model_config_id": model_id})


def test_update_rejects_binding_model_to_billing_only_feature(monkeypatch):
    from internal.exception import ValidateErrorException

    model_id = str(uuid4())
    record = _record(feature_key="tts", model_type="tts")
    model = SimpleNamespace(id=model_id, status="active", provider="p", model_name="tts-1", model_type="tts")
    with pytest.raises(ValidateErrorException):
        _run_update(monkeypatch, record, model, {"model_config_id": model_id})
