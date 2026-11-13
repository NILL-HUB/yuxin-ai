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


def test_render_body_contains_reply_hint_and_token():
    item = type("Item", (), {"title": "周报提醒", "summary": "该写周报了", "reason": "每周五", "priority": "high"})()
    body = mod.ProactiveEmailService._render_body(item, "abcd1234")

    assert "周报提醒" in body and "该写周报了" in body and "XY-abcd1234" in body
    assert "直接回复" in body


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
