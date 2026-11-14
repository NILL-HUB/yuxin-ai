"""主动邮件通道：匹配、清洗、自动回复过滤与 outbox 记录。"""
from email.message import EmailMessage
from uuid import uuid4

import pytest

from internal.service import proactive_email_service as mod


def _reply(*, subject: str, body: str, in_reply_to: str = "", from_addr: str = "u@example.com"):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"User <{from_addr}>"
    msg["To"] = "sys@example.com"
    msg["Message-ID"] = f"<reply-{uuid4().hex}@example.com>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    msg.set_content(body)
    return msg


class _Outbox:
    def __init__(self, *, token: str, header: str, to_email: str = "u@example.com"):
        self.id = uuid4()
        self.token = token
        self.message_id_header = header
        self.to_email = to_email
        self.account_id = uuid4()
        self.conversation_id = None
        self.last_agent_message_id = ""
        self.turn_count = 0


class _FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a, **_k):
        return self

    def order_by(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def all(self):
        return self._rows

    def first(self):
        return None


class _FakeSession:
    def __init__(self, rows):
        self._rows = rows
        self.committed = 0

    def query(self, *_a, **_k):
        return _FakeQuery(self._rows)

    def commit(self):
        self.committed += 1

    def add(self, _obj):
        return None

    def rollback(self):
        return None


def test_strip_quoted_keeps_only_user_text():
    text = "请把周报改成三段\n\n-----原始邮件-----\n主题：小钰动态\n发件人：系统"
    assert mod.ProactiveEmailService._strip_quoted(text) == "请把周报改成三段"


def test_strip_quoted_truncates_long_reply():
    text = "a" * 5000
    assert len(mod.ProactiveEmailService._strip_quoted(text)) == mod._MAX_REPLY_CHARS


def test_extract_body_prefers_plain_text():
    msg = EmailMessage()
    msg.set_content("纯文本正文")
    assert "纯文本正文" in mod.ProactiveEmailService._extract_body(msg)


def test_match_outbox_by_reply_header():
    outbox = _Outbox(token="abcd1234", header="<proactive-1@example.com>")
    service = mod.ProactiveEmailService(session=_FakeSession([outbox]))
    msg = _reply(
        subject="Re: 【钰见我】xx",
        body="继续",
        in_reply_to="<proactive-1@example.com>",
    )

    assert service._match_outbox(msg=msg, subject=str(msg["Subject"])) is outbox


def test_match_outbox_by_subject_token_fallback():
    outbox = _Outbox(token="abcd1234", header="<proactive-2@example.com>")
    service = mod.ProactiveEmailService(session=_FakeSession([outbox]))
    msg = _reply(subject="Re: 小钰动态 [XY-abcd1234]", body="继续")

    assert service._match_outbox(msg=msg, subject=str(msg["Subject"])) is outbox


def test_match_outbox_returns_none_when_no_match():
    outbox = _Outbox(token="abcd1234", header="<proactive-3@example.com>")
    service = mod.ProactiveEmailService(session=_FakeSession([outbox]))
    msg = _reply(subject="无关邮件", body="你好")

    assert service._match_outbox(msg=msg, subject=str(msg["Subject"])) is None


def test_render_body_contains_reply_hint_without_token():
    item = type("Item", (), {"title": "周报提醒", "summary": "该写周报了", "reason": "每周五", "priority": "high"})()
    body = mod.ProactiveEmailService._render_body(item)

    assert "周报提醒" in body and "该写周报了" in body
    assert "直接回复" in body
    assert "XY-" not in body


def test_render_markdown_html_renders_and_escapes():
    html = mod.ProactiveEmailService._render_markdown_html(
        """**加粗**

- 第一项
- 第二项

`code`

<script>alert(1)</script>"""
    )

    assert "<strong>加粗</strong>" in html
    assert "<ul>" in html and "<li>第一项</li>" in html
    assert "<code>code</code>" in html
    assert "<script>" not in html
    assert "钰见我" in html


def test_self_sent_notification_is_ignored_not_executed(monkeypatch):
    """系统自己发出的通知（Message-ID 与 outbox 相同）不得当作用户回复执行。"""
    outbox = _Outbox(token="abcd1234", header="<proactive-9@example.com>")
    service = mod.ProactiveEmailService(session=_FakeSession([outbox]))

    recorded = {}

    def _fake_record_inbound(**kwargs):
        recorded.update(kwargs)
        return object()

    monkeypatch.setattr(service, "_record_inbound", _fake_record_inbound)

    msg = _reply(
        subject="【钰见我】小钰动态 [XY-abcd1234]",
        body="你好，小钰有一件新动态……",
        from_addr="u@example.com",
    )
    msg.replace_header("Message-ID", "<proactive-9@example.com>")
    raw = msg.as_bytes()

    outcome = service._handle_message(raw)

    assert outcome == "ignored"
    assert recorded["error"] == "self_sent_notification"


def test_extract_from_email_handles_non_standard_header():
    """非标准 From（逗号分隔、无尖括号）也要能提取地址，否则真实回复被丢弃。"""
    assert mod._extract_from_email("User, a@b.com") == "a@b.com"
    assert mod._extract_from_email("User <A@B.com>") == "a@b.com"
    assert mod._extract_from_email("a@b.com") == "a@b.com"
    assert mod._extract_from_email("") == ""


def test_mailbox_token_regex_accepts_long_random_token():
    token = "a" * 32
    assert mod._MAILBOX_TOKEN_RE.search(f"Re: 小钰动态 [XY-{token}]")


def test_reply_quota_blocks_after_limit(monkeypatch):
    class _Redis:
        def __init__(self):
            self.values = {}

        def incr(self, key):
            self.values[key] = self.values.get(key, 0) + 1
            return self.values[key]

        def expire(self, key, seconds):
            return True

    monkeypatch.setattr(
        "internal.extension.redis_extension.redis_client", _Redis()
    )

    results = [mod.ProactiveEmailService._consume_reply_quota("acc-1") for _ in range(7)]
    assert results[:6] == [(True, "")] * 6
    assert results[6] == (False, "burst_limited_1m")


class _FakeQueryOne:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a, **_k):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def one_or_none(self):
        return self._rows[0] if len(self._rows) == 1 else None


class _SessionByModel:
    def __init__(self, account):
        self.account = account

    def query(self, model, *_a, **_k):
        from internal.model import Account

        if model is Account:
            return _FakeQueryOne([self.account])
        return _FakeQueryOne([])

    def add(self, _obj):
        return None

    def commit(self):
        return None

    def rollback(self):
        return None


def _account_for(outbox, *, verified: bool):
    from datetime import datetime

    return type(
        "Account",
        (),
        {
            "id": outbox.account_id,
            "email_verified_at": datetime(2026, 11, 1) if verified else None,
        },
    )()


def test_reply_to_answered_outbox_is_allowed_for_multi_turn(monkeypatch):
    """同一主题允许多轮往返：已 replied 的 outbox 仍接受后续回复。"""
    outbox = _Outbox(token="abcd1234", header="<proactive-10@example.com>")
    outbox.status = "replied"
    outbox.turn_count = 1
    service = mod.ProactiveEmailService(session=_SessionByModel(_account_for(outbox, verified=True)))
    recorded = {}
    triggered = {}
    monkeypatch.setattr(service, "_match_outbox", lambda **_k: outbox)
    monkeypatch.setattr(service, "_record_inbound", lambda **kw: recorded.update(kw) or type("Inbound", (), {})())
    monkeypatch.setattr(service, "_consume_reply_quota", lambda *_a, **_k: (True, ""))
    monkeypatch.setattr(service, "_trigger_agent", lambda **kw: triggered.update(kw) or "run-1")

    outcome = service._handle_message(
        _reply(subject="Re: [XY-abcd1234]", body="继续", in_reply_to="<proactive-10@example.com>").as_bytes()
    )

    assert outcome == "processed"
    assert recorded["status"] == "processed"
    assert triggered["text"] == "继续"
    assert outbox.turn_count == 2


def test_reply_from_unverified_email_is_ignored(monkeypatch):
    """未验证邮箱不能作为“发指令”的授权依据。"""
    outbox = _Outbox(token="abcd1234", header="<proactive-11@example.com>")
    outbox.status = "sent"
    service = mod.ProactiveEmailService(session=_SessionByModel(_account_for(outbox, verified=False)))
    recorded = {}
    monkeypatch.setattr(service, "_match_outbox", lambda **_k: outbox)
    monkeypatch.setattr(service, "_record_inbound", lambda **kw: recorded.update(kw) or object())

    outcome = service._handle_message(
        _reply(subject="Re: [XY-abcd1234]", body="继续", in_reply_to="<proactive-11@example.com>").as_bytes()
    )

    assert outcome == "ignored"
    assert recorded["error"] == "email_unverified"


class _SessionWithOutbox:
    def __init__(self, outbox):
        self.outbox = outbox

    def query(self, model, *_a, **_k):
        return _FakeQueryOne([self.outbox])

    def add(self, _obj):
        return None

    def commit(self):
        return None


def test_send_agent_reply_prefers_triggering_message_id(monkeypatch):
    """回信线程必须串到「触发本次 run 的那封邮件」，而不是被后一封覆盖的 last_inbound。"""
    from datetime import datetime
    from uuid import uuid4

    class _OutboxRow:
        id = uuid4()
        to_email = "u@example.com"
        subject = "【钰见我】测试"
        token = "abcd1234"
        message_id_header = "<proactive-root@example.com>"
        last_inbound_message_id = "<latest@example.com>"
        last_agent_message_id = ""
        conversation_id = None
        turn_count = 1

    outbox = _OutboxRow()
    service = mod.ProactiveEmailService(session=_SessionWithOutbox(outbox))
    captured = {}

    monkeypatch.setattr(
        "internal.service.mail_config_service.MailConfigService.get_send_config",
        lambda self: {
            "smtp_host": "smtp.test",
            "smtp_port": "465",
            "use_ssl": True,
            "username": "sys@test.com",
            "password": "x",
            "default_sender": "sys@test.com",
            "timeout": "30",
        },
    )
    monkeypatch.setattr(
        "internal.service.mail_config_service.send_smtp",
        lambda cfg, **kw: captured.update(kw) or {"server": "smtp.test", "recipients": 1},
    )

    ok = service.send_agent_reply(
        outbox_id=outbox.id, answer="回答", reply_to="<trigger@example.com>"
    )

    assert ok
    assert captured["headers"]["In-Reply-To"] == "<trigger@example.com>"
    assert captured["headers"]["X-Yujianwo-Thread"] == "abcd1234"
    assert "<proactive" not in captured["subject"]
    assert "XY-" not in captured["subject"]
    assert "<proactive-root@example.com>" in captured["headers"]["References"]
    assert captured["recipients"] == ["u@example.com"]


def test_agent_reply_subject_strips_legacy_token(monkeypatch):
    """历史 outbox 主题带 [XY-token] 时，回信主题必须清洗掉（用户可见位置不泄露）。"""
    from uuid import uuid4

    class _OutboxRow:
        id = uuid4()
        to_email = "u@example.com"
        subject = "【钰见我·小钰动态】QQ 真实链路测试 [XY-fdfbc68c54ed15a6c8e69f9181f810f1]"
        token = "fdfbc68c54ed15a6c8e69f9181f810f1"
        message_id_header = "<proactive-root@example.com>"
        last_inbound_message_id = "<trigger@example.com>"
        last_agent_message_id = ""
        conversation_id = None
        turn_count = 2

    outbox = _OutboxRow()
    service = mod.ProactiveEmailService(session=_SessionWithOutbox(outbox))
    captured = {}
    monkeypatch.setattr(
        "internal.service.mail_config_service.MailConfigService.get_send_config",
        lambda self: {
            "smtp_host": "smtp.test",
            "smtp_port": "465",
            "use_ssl": True,
            "username": "sys@test.com",
            "password": "x",
            "default_sender": "sys@test.com",
            "timeout": "30",
        },
    )
    monkeypatch.setattr(
        "internal.service.mail_config_service.send_smtp",
        lambda cfg, **kw: captured.update(kw) or {"server": "smtp.test"},
    )

    assert service.send_agent_reply(outbox_id=outbox.id, answer="产物", reply_to="<trigger@example.com>")
    assert captured["subject"] == "Re: 【钰见我·小钰动态】QQ 真实链路测试"
    assert "XY-" not in captured["subject"]


def test_agent_reply_plain_body_has_no_markdown_marks(monkeypatch):
    """纯文本 part 不能是 Markdown 原文：QQ 客户端展示 text/plain 时会露出裸标记。"""
    from uuid import uuid4

    class _OutboxRow:
        id = uuid4()
        to_email = "u@example.com"
        subject = "【钰见我·小钰动态】结论"
        token = "abcd1234"
        message_id_header = "<proactive-root@example.com>"
        last_inbound_message_id = "<trigger@example.com>"
        last_agent_message_id = ""
        conversation_id = None
        turn_count = 1

    outbox = _OutboxRow()
    service = mod.ProactiveEmailService(session=_SessionWithOutbox(outbox))
    captured = {}
    monkeypatch.setattr(
        "internal.service.mail_config_service.MailConfigService.get_send_config",
        lambda self: {
            "smtp_host": "smtp.test",
            "smtp_port": "465",
            "use_ssl": True,
            "username": "sys@test.com",
            "password": "x",
            "default_sender": "sys@test.com",
            "timeout": "30",
        },
    )
    monkeypatch.setattr(
        "internal.service.mail_config_service.send_smtp",
        lambda cfg, **kw: captured.update(kw) or {"server": "smtp.test"},
    )

    assert service.send_agent_reply(
        outbox_id=outbox.id,
        answer="**加粗结论**\n- 第一项\n- `code`",
        reply_to="<trigger@example.com>",
    )
    plain = captured["body"]
    assert "**" not in plain
    assert "`" not in plain
    assert "- 第一项" not in plain
    assert "加粗结论" in plain
    assert "· 第一项" in plain
    assert "code" in plain
    # HTML part 同源：紧贴段落的列表也被识别为真正的 <ul>
    assert "<ul>" in captured["html"] and "<li>第一项</li>" in captured["html"]


def test_agent_reply_message_is_ignored(monkeypatch):
    """小钰自己的回信落回收件箱时，不能当作用户回复再次执行（防自循环）。"""
    outbox = _Outbox(token="abcd1234", header="<proactive-12@example.com>")
    outbox.status = "replied"
    outbox.last_agent_message_id = ""
    service = mod.ProactiveEmailService(session=_SessionByModel(_account_for(outbox, verified=True)))
    recorded = {}
    monkeypatch.setattr(service, "_match_outbox", lambda **_k: outbox)
    monkeypatch.setattr(service, "_record_inbound", lambda **kw: recorded.update(kw) or object())

    msg = _reply(subject="Re: [XY-abcd1234]", body="这是小钰的回信内容", from_addr="u@example.com")
    msg.replace_header("Message-ID", "<agent-reply-deadbeef@example.com>")

    outcome = service._handle_message(msg.as_bytes())

    assert outcome == "ignored"
    assert recorded["error"] == "self_sent_agent_reply"


def test_system_sender_message_is_ignored(monkeypatch):
    """From 等于系统发件人的邮件一律忽略（163 自测时与系统邮箱同址）。"""
    outbox = _Outbox(token="abcd1234", header="<proactive-13@example.com>")
    outbox.status = "sent"
    outbox.last_agent_message_id = ""
    service = mod.ProactiveEmailService(session=_SessionByModel(_account_for(outbox, verified=True)))
    recorded = {}
    monkeypatch.setattr(service, "_match_outbox", lambda **_k: outbox)
    monkeypatch.setattr(service, "_record_inbound", lambda **kw: recorded.update(kw) or object())
    monkeypatch.setattr(
        "internal.service.mail_config_service.MailConfigService.get_send_config",
        lambda self: {"default_sender": "sys@example.com", "smtp_host": "smtp.test"},
    )

    msg = _reply(subject="Re: [XY-abcd1234]", body="系统自己的回信", from_addr="sys@example.com")

    outcome = service._handle_message(msg.as_bytes())

    assert outcome == "ignored"
    assert recorded["error"] == "self_sent_sender"
