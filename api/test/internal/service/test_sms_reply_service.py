"""短信上行处理测试：零歧义决议（防呆）、意见注入、忽略规则。"""

from types import SimpleNamespace
from uuid import uuid4

from internal.service.sms_reply_service import (
    SmsReplyService,
    looks_like_message,
    parse_decision,
)


def _injector_with(**services):
    by_name = dict(services)
    return SimpleNamespace(get=lambda cls: by_name[cls.__name__])


def _session_with_pending(rows):
    return SimpleNamespace(
        query=lambda *_a, **_k: SimpleNamespace(
            filter=lambda *_a, **_k: SimpleNamespace(all=lambda: rows)
        )
    )


def _account():
    return SimpleNamespace(id=uuid4(), assistant_agent_conversation_id="conv-1")


class TestParseDecision:
    def test_accepts_approve_variants(self):
        for text in ("Y", "y", " 同意 ", "好!", "可以。", "1", "yes", "OK", "批准"):
            assert parse_decision(text) == "confirm", text

    def test_accepts_reject_variants(self):
        for text in ("N", "n", "拒绝", "不行", "不要", "取消", "2", "no", "驳回"):
            assert parse_decision(text) == "cancel", text

    def test_rejects_non_decision(self):
        for text in ("B", "x", "帮我看看这个", "同意但这个要先评估"):
            assert parse_decision(text) is None, text


class TestLooksLikeMessage:
    def test_accepts_opinion_text(self):
        assert looks_like_message("周报模板加一个汇总段落")
        assert looks_like_message("加汇总")  # 3 个中文字
        assert looks_like_message("please add a summary section")
        assert looks_like_message("https://example.com/x")

    def test_rejects_noise(self):
        assert not looks_like_message("B")
        assert not looks_like_message("x")
        assert not looks_like_message("改")
        assert not looks_like_message("ok")
        assert not looks_like_message("abc")


def test_handle_inbound_unknown_phone(monkeypatch):
    fake = _injector_with(AccountService=SimpleNamespace(get_account_by_phone=lambda _p: None))
    monkeypatch.setattr("app.http.module.injector", fake)

    result = SmsReplyService(session=SimpleNamespace()).handle_inbound("+8613800000000", "你好")

    assert result == {"ok": False, "reason": "unknown_phone"}


class TestZeroAmbiguityDecision:
    def test_single_pending_executes(self, monkeypatch):
        account = _account()
        target = SimpleNamespace(id=uuid4(), tool_name="os_system_control", status="pending")
        calls = []
        fake = _injector_with(
            AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account),
            ToolConfirmationService=SimpleNamespace(
                confirm=lambda cid, acc: calls.append(("confirm", cid)),
                cancel=lambda cid, acc: calls.append(("cancel", cid)),
            ),
        )
        monkeypatch.setattr("app.http.module.injector", fake)
        service = SmsReplyService(session=_session_with_pending([target]))

        result = service.handle_inbound("13800000000", "Y")

        assert result["ok"] is True
        assert result["resolved"] == "confirm"
        assert result["tool_name"] == "os_system_control"
        assert calls == [("confirm", str(target.id))]

    def test_single_pending_cancel(self, monkeypatch):
        account = _account()
        target = SimpleNamespace(id=uuid4(), tool_name="t", status="pending")
        calls = []
        fake = _injector_with(
            AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account),
            ToolConfirmationService=SimpleNamespace(
                confirm=lambda cid, acc: calls.append(("confirm", cid)),
                cancel=lambda cid, acc: calls.append(("cancel", cid)),
            ),
        )
        monkeypatch.setattr("app.http.module.injector", fake)
        service = SmsReplyService(session=_session_with_pending([target]))

        result = service.handle_inbound("13800000000", "拒绝")

        assert result["resolved"] == "cancel"
        assert calls == [("cancel", str(target.id))]

    def test_multiple_pending_is_not_processed(self, monkeypatch):
        """多条待决：短信侧绝不猜「批哪条」——不处理、不误批（用户手快也没有副作用）。"""
        account = _account()
        rows = [
            SimpleNamespace(id=uuid4(), tool_name="a", status="pending"),
            SimpleNamespace(id=uuid4(), tool_name="b", status="pending"),
        ]
        calls = []
        fake = _injector_with(
            AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account),
            ToolConfirmationService=SimpleNamespace(
                confirm=lambda *a: calls.append(a), cancel=lambda *a: calls.append(a)
            ),
        )
        monkeypatch.setattr("app.http.module.injector", fake)
        service = SmsReplyService(session=_session_with_pending(rows))

        result = service.handle_inbound("13800000000", "Y")

        assert result["ok"] is False
        assert result["reason"] == "ambiguous_multiple_pending"
        assert calls == []

    def test_no_pending_is_not_processed(self, monkeypatch):
        account = _account()
        fake = _injector_with(
            AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account),
        )
        monkeypatch.setattr("app.http.module.injector", fake)
        service = SmsReplyService(session=_session_with_pending([]))

        result = service.handle_inbound("13800000000", "Y")

        assert result["ok"] is False
        assert result["reason"] == "no_pending"


def test_noise_is_ignored_not_injected(monkeypatch):
    """手快打错（如 "B"）：不处理、不注入——等待用户正确的回复。"""
    account = _account()
    fake = _injector_with(AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account))
    monkeypatch.setattr("app.http.module.injector", fake)
    service = SmsReplyService(session=SimpleNamespace())
    injected = []
    monkeypatch.setattr(
        service, "_inject_message", lambda acct, text: injected.append(text) or {"ok": True}
    )

    result = service.handle_inbound("13800000000", "B")

    assert result["ok"] is False
    assert result["reason"] == "unrecognized_ignored"
    assert injected == []


def test_handle_inbound_free_text_injects(monkeypatch):
    account = _account()
    fake = _injector_with(AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account))
    monkeypatch.setattr("app.http.module.injector", fake)

    service = SmsReplyService(session=SimpleNamespace())
    captured = {}

    def _fake_inject(acct, text):
        captured["account"] = acct
        captured["text"] = text
        return {"ok": True, "injected": True, "conversation_id": acct.assistant_agent_conversation_id}

    monkeypatch.setattr(service, "_inject_message", _fake_inject)

    result = service.handle_inbound("13800000000", "周报模板需要改进，加一个汇总段落")

    assert result["injected"] is True
    assert captured["account"] is account
    assert "周报模板" in captured["text"]


def test_inject_message_registers_daemon_thread(monkeypatch):
    """注入走后台守护线程（不阻塞回调响应）；此处只验证线程注册与返回结构。"""
    import internal.service.sms_reply_service as module

    started = {}

    class _FakeThread:
        def __init__(self, target=None, daemon=None):
            started["target"] = target
            started["daemon"] = daemon

        def start(self):
            started["started"] = True

    monkeypatch.setattr(module.threading, "Thread", _FakeThread)
    account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id="conv-9")

    result = SmsReplyService(session=SimpleNamespace())._inject_message(account, "改进建议")

    assert result == {"ok": True, "injected": True, "conversation_id": "conv-9"}
    assert started.get("started") is True and started.get("daemon") is True
    assert callable(started.get("target"))
