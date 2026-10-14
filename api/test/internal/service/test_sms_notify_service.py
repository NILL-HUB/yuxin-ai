"""短信审批通知服务测试：四重门控（配置/开关/手机号/频控）、短码与发送参数。"""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from internal.service.sms_notify_service import SmsNotifyService, short_code_for


def _account(**overrides):
    base = {
        "id": uuid4(),
        "sms_notify_enabled": True,
        "phone": "13800000001",
        "phone_verified_at": datetime(2026, 1, 1),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _confirmation(account, **overrides):
    base = {
        "id": str(uuid4()),
        "owner_account_id": account.id,
        "execution_summary": "删除 3 个旧文件",
        "sms_notified_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _service(account, *, recent_sent=0, channel_ready=True):
    session = SimpleNamespace(
        query=lambda *_a, **_k: SimpleNamespace(
            filter=lambda *_a, **_k: SimpleNamespace(one_or_none=lambda: account)
        ),
        commit=lambda: None,
        rollback=lambda: None,
    )
    svc = SmsNotifyService(session=session)
    svc._channel_ready = lambda: (channel_ready, "" if channel_ready else "sms_not_configured")
    svc._recent_sent_count = lambda _owner: recent_sent
    return svc


def _capture_send(monkeypatch):
    captured = {}

    def _fake_send(self, phone, params, *, template_code=""):
        captured["phone"] = phone
        captured["params"] = params
        return {"provider": "tencent"}

    monkeypatch.setattr("internal.service.sms_service.SmsService.send_notification", _fake_send)
    return captured


def test_short_code_is_uuid_hex_prefix():
    assert short_code_for("F0583CD1-91B8-4C2A-9F00-1234567890AB") == "f0583c"
    assert short_code_for("") == ""


def test_skips_when_channel_not_ready():
    account = _account()
    svc = _service(account, channel_ready=False)
    result = svc.notify_confirmation(_confirmation(account))
    assert result["skipped"] is True
    assert result["reason"] == "sms_not_configured"


def test_skips_when_user_disabled():
    account = _account(sms_notify_enabled=False)
    result = _service(account).notify_confirmation(_confirmation(account))
    assert result["skipped"] is True
    assert result["reason"] == "user_disabled"


def test_skips_without_phone():
    account = _account(phone="")
    result = _service(account).notify_confirmation(_confirmation(account))
    assert result["reason"] == "no_phone"


def test_skips_when_phone_unverified():
    account = _account(phone_verified_at=None)
    result = _service(account).notify_confirmation(_confirmation(account))
    assert result["reason"] == "phone_unverified"


def test_skips_when_rate_limited():
    account = _account()
    result = _service(account, recent_sent=5).notify_confirmation(_confirmation(account))
    assert result["skipped"] is True
    assert result["reason"] == "rate_limited"


def test_sends_with_short_code_and_marks_anchor(monkeypatch):
    account = _account()
    confirmation = _confirmation(account)
    captured = _capture_send(monkeypatch)

    result = _service(account).notify_confirmation(confirmation)

    assert result["ok"] is True
    assert result["short_code"] == short_code_for(confirmation.id)
    assert captured["phone"] == account.phone
    assert captured["params"] == {"1": "删除 3 个旧文件", "2": result["short_code"]}
    # 频控锚点：发送成功才写入
    assert confirmation.sms_notified_at is not None


def test_summary_truncated_to_limit(monkeypatch):
    account = _account()
    confirmation = _confirmation(account, execution_summary="非" * 50)
    captured = _capture_send(monkeypatch)

    result = _service(account).notify_confirmation(confirmation)

    assert result["ok"] is True
    assert captured["params"]["1"] == "非" * 19 + "…"
    assert len(captured["params"]["1"]) == 20


def test_send_failure_is_reported_not_raised(monkeypatch):
    account = _account()
    confirmation = _confirmation(account)

    def _boom(self, phone, params, *, template_code=""):
        raise RuntimeError("腾讯云短信失败: LimitExceeded")

    monkeypatch.setattr("internal.service.sms_service.SmsService.send_notification", _boom)

    result = _service(account).notify_confirmation(confirmation)

    assert result["ok"] is False
    assert "send_failed" in result["reason"]
    assert confirmation.sms_notified_at is None  # 失败不写锚点（可重试）
