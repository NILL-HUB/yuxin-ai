"""短信审批通知服务测试：四重门控 + 单条/聚合双模板策略。"""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from internal.service.sms_notify_service import SmsNotifyService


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


def _service(account, *, recent_sent=0, pending_count=1, channel_ready=True):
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
    svc._pending_count = lambda _owner: pending_count
    return svc


def _patch_sms(monkeypatch, *, aggregate_template="T-agg"):
    captured = {}

    def _fake_send(self, phone, params, *, template_code=""):
        captured["phone"] = phone
        captured["params"] = params
        captured["template_code"] = template_code
        return {"provider": "tencent"}

    monkeypatch.setattr(
        "internal.service.sms_service.SmsService.get_config",
        lambda self: {"aggregate_template_code": aggregate_template},
    )
    monkeypatch.setattr("internal.service.sms_service.SmsService.send_notification", _fake_send)
    return captured


# ---------------------------------------------------------------------------
# 四重门控
# ---------------------------------------------------------------------------


def test_skips_when_channel_not_ready():
    account = _account()
    result = _service(account, channel_ready=False).notify_confirmation(_confirmation(account))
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


# ---------------------------------------------------------------------------
# 单条 / 聚合双模板策略
# ---------------------------------------------------------------------------


def test_single_pending_uses_single_template(monkeypatch):
    """恰 1 条待决：单条模板（含「回复 Y/N」引导）——回复零歧义。"""
    account = _account()
    confirmation = _confirmation(account)
    captured = _patch_sms(monkeypatch)

    result = _service(account, pending_count=1).notify_confirmation(confirmation)

    assert result["ok"] is True
    assert result["kind"] == "single"
    assert result["pending_count"] == 1
    assert captured["phone"] == account.phone
    assert captured["params"] == {"1": "删除 3 个旧文件"}
    assert captured["template_code"] == ""  # 用配置默认（notification_template_code）
    assert confirmation.sms_notified_at is not None  # 频控锚点（发送成功才写）


def test_single_template_truncates_summary(monkeypatch):
    account = _account()
    confirmation = _confirmation(account, execution_summary="非" * 50)
    captured = _patch_sms(monkeypatch)

    result = _service(account, pending_count=1).notify_confirmation(confirmation)

    assert result["ok"] is True
    assert captured["params"]["1"] == "非" * 19 + "…"
    assert len(captured["params"]["1"]) == 20


def test_multiple_pending_uses_aggregate_template(monkeypatch):
    """多条待决：聚合提醒（「您有 N 项待确认」）——不引导快捷回复（防呆）。"""
    account = _account()
    confirmation = _confirmation(account)
    captured = _patch_sms(monkeypatch)

    result = _service(account, pending_count=3).notify_confirmation(confirmation)

    assert result["ok"] is True
    assert result["kind"] == "aggregate"
    assert captured["params"] == {"1": "3"}
    assert captured["template_code"] == "T-agg"
    assert confirmation.sms_notified_at is not None


def test_aggregate_template_missing_skips(monkeypatch):
    """聚合模板未配置时不降级用单条模板（变量错配），直接跳过。"""
    account = _account()
    confirmation = _confirmation(account)
    captured = _patch_sms(monkeypatch, aggregate_template="")

    result = _service(account, pending_count=3).notify_confirmation(confirmation)

    assert result["skipped"] is True
    assert result["reason"] == "aggregate_template_missing"
    assert captured == {}
    assert confirmation.sms_notified_at is None


def test_send_failure_is_reported_not_raised(monkeypatch):
    account = _account()
    confirmation = _confirmation(account)

    def _boom(self, phone, params, *, template_code=""):
        raise RuntimeError("腾讯云短信失败: LimitExceeded")

    monkeypatch.setattr(
        "internal.service.sms_service.SmsService.get_config",
        lambda self: {"aggregate_template_code": "T-agg"},
    )
    monkeypatch.setattr("internal.service.sms_service.SmsService.send_notification", _boom)

    result = _service(account, pending_count=1).notify_confirmation(confirmation)

    assert result["ok"] is False
    assert "send_failed" in result["reason"]
    assert confirmation.sms_notified_at is None  # 失败不写锚点（可重试）
