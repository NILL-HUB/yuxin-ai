"""Web Push 订阅与发送单测（不依赖真实浏览器推送服务）。

覆盖：endpoint 哈希稳定性、订阅幂等、退订范围、410/失败计数停用、发送跳过语义、
VAPID 生成与轮换。真实浏览器（Edge/iOS Safari）端到端由人工/浏览器自动化验证。
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from internal.service.web_push_service import (
    MAX_FAILURES,
    WebPushService,
    _endpoint_hash,
)


def test_endpoint_hash_is_stable_and_unique():
    endpoint = "https://updates.push.services.mozilla.com/wpush/v2/abc"
    assert _endpoint_hash(endpoint) == _endpoint_hash(endpoint)
    assert len(_endpoint_hash(endpoint)) == 64
    assert _endpoint_hash(endpoint) != _endpoint_hash(endpoint + "x")


def test_subscribe_is_idempotent_and_platform_detected(app):
    with app.app_context():
        service = WebPushService()
        account_id = uuid4()
        endpoint = f"https://updates.push.services.mozilla.com/wpush/v2/{uuid4()}"
        first = service.subscribe(
            account_id,
            endpoint=endpoint,
            p256dh="B" + "x" * 86,
            auth="a" * 22,
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) Safari",
        )
        second = service.subscribe(
            account_id,
            endpoint=endpoint,
            p256dh="B" + "x" * 86,
            auth="a" * 22,
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) Safari",
        )
        assert first["id"] == second["id"], "同 endpoint 必须复用同一行"
        assert first["platform"] == "ios"
        active = [item for item in service.list_subscriptions(account_id) if item["active"]]
        assert len(active) == 1
        service.unsubscribe(account_id)


def test_subscribe_rejects_incomplete_or_insecure(app):
    with app.app_context():
        service = WebPushService()
        with pytest.raises(ValueError):
            service.subscribe(uuid4(), endpoint="", p256dh="x", auth="y")
        with pytest.raises(ValueError):
            service.subscribe(uuid4(), endpoint="http://insecure.example/x", p256dh="x", auth="y")


def test_unsubscribe_targets_one_or_all(app):
    with app.app_context():
        service = WebPushService()
        account_id = uuid4()
        first = f"https://apple.example/{uuid4()}"
        second = f"https://apple.example/{uuid4()}"
        service.subscribe(account_id, endpoint=first, p256dh="B1", auth="a1")
        service.subscribe(account_id, endpoint=second, p256dh="B2", auth="a2")

        assert service.unsubscribe(account_id, endpoint=first)["removed"] == 1
        remaining = [item for item in service.list_subscriptions(account_id) if item["active"]]
        assert len(remaining) == 1

        assert service.unsubscribe(account_id)["removed"] == 1
        assert not [item for item in service.list_subscriptions(account_id) if item["active"]]


def test_record_result_marks_gone_and_counts_failures(app):
    with app.app_context():
        from internal.model import WebPushSubscription

        service = WebPushService()
        account_id = uuid4()
        sub = service.subscribe(
            account_id, endpoint=f"https://apple.example/{uuid4()}", p256dh="B", auth="a"
        )
        row = (
            service.session.query(WebPushSubscription)
            .filter(WebPushSubscription.id == sub["id"])
            .one()
        )
        # 410：永久失效，直接停用
        service._record_result(row, ok=False, detail="gone", status_code=410)
        assert row.active is False
        assert "410" in row.last_error

        # 非 410 失败累计到阈值才停用
        sub2 = service.subscribe(
            account_id, endpoint=f"https://apple.example/{uuid4()}", p256dh="B", auth="a"
        )
        row2 = (
            service.session.query(WebPushSubscription)
            .filter(WebPushSubscription.id == sub2["id"])
            .one()
        )
        for _ in range(MAX_FAILURES - 1):
            service._record_result(row2, ok=False, detail="boom", status_code=500)
            assert row2.active is True
        service._record_result(row2, ok=False, detail="boom", status_code=500)
        assert row2.active is False

        # 成功清零
        sub3 = service.subscribe(
            account_id, endpoint=f"https://apple.example/{uuid4()}", p256dh="B", auth="a"
        )
        row3 = (
            service.session.query(WebPushSubscription)
            .filter(WebPushSubscription.id == sub3["id"])
            .one()
        )
        service._record_result(row3, ok=False, detail="boom", status_code=500)
        service._record_result(row3, ok=True, detail="", status_code=200)
        assert row3.failure_count == 0
        assert row3.active is True
        service.unsubscribe(account_id)


def test_notify_skips_when_disabled_or_no_subscription(app, monkeypatch):
    with app.app_context():
        from internal.service import push_config_service as cfg_module

        monkeypatch.setattr(
            cfg_module.PushConfigService,
            "get_runtime_config",
            lambda self: {"webpush": {"enabled": False, "private_key": "x", "subject": ""}},
        )
        result = WebPushService().notify_account(uuid4(), title="t", body="b")
        assert result["skipped"] is True and result["reason"] == "disabled"

        monkeypatch.setattr(
            cfg_module.PushConfigService,
            "get_runtime_config",
            lambda self: {"webpush": {"enabled": True, "private_key": "x", "subject": ""}},
        )
        result = WebPushService().notify_account(uuid4(), title="t", body="b")
        assert result["skipped"] is True and result["reason"] == "no_subscription"


def test_notify_sends_payload_via_webpush(app, monkeypatch):
    with app.app_context():
        from internal.service import push_config_service as cfg_module

        service = WebPushService()
        account_id = uuid4()
        service.subscribe(account_id, endpoint=f"https://apple.example/{uuid4()}", p256dh="B", auth="a")

        captured = {}

        def fake_webpush(**kwargs):
            captured.update(kwargs)

        monkeypatch.setitem(__import__("sys").modules, "pywebpush", type(
            "M", (), {"webpush": staticmethod(fake_webpush), "WebPushException": type("E", (Exception,), {})}
        ))
        monkeypatch.setattr(
            cfg_module.PushConfigService,
            "get_runtime_config",
            lambda self: {
                "webpush": {"enabled": True, "private_key": "-----PEM-----", "subject": "mailto:a@b.c"}
            },
        )
        result = service.notify_account(account_id, title="审批提醒", body="有新的待审批", click_url="/approvals")
        assert result["ok"] is True
        assert captured["subscription_info"]["endpoint"].startswith("https://apple.example/")
        assert captured["vapid_claims"]["sub"] == "mailto:a@b.c"
        assert '"title": "审批提醒"' in captured["data"] or "审批提醒" in captured["data"]
        service.unsubscribe(account_id)


def test_vapid_keys_generated_and_rotated(app):
    with app.app_context():
        from internal.service.push_config_service import PushConfigService

        service = PushConfigService()
        first = service.ensure_vapid_keys()
        assert len(first["public_key"]) >= 80
        assert first["rotated"] is False

        again = service.ensure_vapid_keys()
        assert again["public_key"] == first["public_key"]

        rotated = service.ensure_vapid_keys(force=True)
        assert rotated["rotated"] is True
        assert rotated["public_key"] != first["public_key"]
