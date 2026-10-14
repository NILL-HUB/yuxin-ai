"""短信上行处理测试：决议解析、短码匹配（防误批）、自由文本注入。"""

from types import SimpleNamespace
from uuid import uuid4

from internal.service.sms_reply_service import SmsReplyService, parse_decision


def _injector_with(**services):
    by_name = dict(services)
    return SimpleNamespace(get=lambda cls: by_name[cls.__name__])


def _session_with_pending(rows):
    return SimpleNamespace(
        query=lambda *_a, **_k: SimpleNamespace(
            filter=lambda *_a, **_k: SimpleNamespace(
                order_by=lambda *_a, **_k: SimpleNamespace(all=lambda: rows)
            )
        )
    )


def test_parse_decision_accepts_variants():
    assert parse_decision("Y 1a2b3c") == ("confirm", "1a2b3c")
    assert parse_decision("y1A2B3C") == ("confirm", "1a2b3c")
    assert parse_decision("同意 1a2b3c") == ("confirm", "1a2b3c")
    assert parse_decision("N,1a2b3c") == ("cancel", "1a2b3c")
    assert parse_decision("拒绝 1a2b3c") == ("cancel", "1a2b3c")


def test_parse_decision_rejects_bare_or_ambiguous():
    # 裸 Y 不决议任何一条（防「在等 A 却批了 B」）；短码必须 6 位 hex
    assert parse_decision("Y") is None
    assert parse_decision("同意") is None
    assert parse_decision("Y abc") is None
    assert parse_decision("你好，帮我改一下周报模板") is None
    assert parse_decision("Y 1a2b3c 请再确认") is None


def test_handle_inbound_unknown_phone(monkeypatch):
    fake = _injector_with(AccountService=SimpleNamespace(get_account_by_phone=lambda _p: None))
    monkeypatch.setattr("app.http.module.injector", fake)

    result = SmsReplyService(session=SimpleNamespace()).handle_inbound("+8613800000000", "你好")

    assert result == {"ok": False, "reason": "unknown_phone"}


def test_handle_inbound_decision_confirm(monkeypatch):
    account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
    target = SimpleNamespace(id=uuid4(), tool_name="os_system_control", status="pending")
    short = str(target.id).replace("-", "")[:6]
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
    result = service.handle_inbound("13800000000", f"Y {short}")

    assert result["ok"] is True
    assert result["resolved"] == "confirm"
    assert result["tool_name"] == "os_system_control"
    assert calls == [("confirm", str(target.id))]


def test_handle_inbound_decision_short_code_no_match(monkeypatch):
    account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
    target = SimpleNamespace(id=uuid4(), tool_name="t", status="pending")
    calls = []
    fake = _injector_with(
        AccountService=SimpleNamespace(get_account_by_phone=lambda _p: account),
        ToolConfirmationService=SimpleNamespace(
            confirm=lambda cid, acc: calls.append(cid), cancel=lambda cid, acc: calls.append(cid)
        ),
    )
    monkeypatch.setattr("app.http.module.injector", fake)

    service = SmsReplyService(session=_session_with_pending([target]))
    result = service.handle_inbound("13800000000", "Y ffffff")  # 不存在的短码

    assert result["ok"] is False
    assert result["reason"] == "short_code_no_match"
    assert calls == []  # 不误批任何审批


def test_handle_inbound_free_text_injects(monkeypatch):
    account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id="conv-1")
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
