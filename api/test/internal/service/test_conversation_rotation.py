"""会话自动轮换：判定与交接文本单测（纯函数，不连库）。"""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from internal.service.conversation_rotation import (
    build_handoff_summary,
    should_rotate_conversation,
)

_NOW = datetime(2026, 11, 16, 12, 0, 0)


def _rotate(**overrides):
    payload = {
        "message_seq": 0,
        "last_message_at": None,
        "now": _NOW,
        "max_turns": 300,
        "idle_hours": 0,
    }
    payload.update(overrides)
    return should_rotate_conversation(**payload)


def test_rotate_by_turn_count():
    assert _rotate(message_seq=300) is True
    assert _rotate(message_seq=299) is False


def test_rotate_by_idle_hours():
    last = _NOW - timedelta(hours=72)
    assert _rotate(last_message_at=last, idle_hours=48) is True
    assert _rotate(last_message_at=last, idle_hours=96) is False


def test_rotate_requires_last_message_for_idle_rule():
    assert _rotate(last_message_at=None, idle_hours=48) is False


def test_rotate_disabled_when_thresholds_are_zero():
    last = _NOW - timedelta(days=365)
    assert (
        _rotate(
            message_seq=9999,
            last_message_at=last,
            max_turns=0,
            idle_hours=0,
        )
        is False
    )


def test_handoff_summary_keeps_tail_and_caps_length():
    summary = "旧内容" * 300 + "最新结论"

    handoff = build_handoff_summary(summary, max_chars=100)

    assert len(handoff) == 100
    assert handoff.endswith("最新结论")


def test_handoff_summary_handles_empty():
    assert build_handoff_summary("") == ""
    assert build_handoff_summary(None) == ""


# ---------------------------------------------------------------------------
# 轮换交接：新会话带上上一会话摘要 / 事实台账 / 设备绑定 / 指针
# ---------------------------------------------------------------------------
class _AccountQuery:
    def __init__(self, account):
        self._account = account

    def filter(self, *_args, **_kwargs):
        return self

    def with_for_update(self):
        return self

    def one_or_none(self):
        return self._account


class _EmptyQuery:
    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return None

    def all(self):
        return []


class _FakeSession:
    def __init__(self, account):
        self._account = account
        self.added = []

    def query(self, model):
        if getattr(model, "__name__", "") == "Account":
            return _AccountQuery(self._account)
        return _EmptyQuery()

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()


class _FakeDb:
    def __init__(self, account):
        self.session = _FakeSession(account)
        self.commits = 0

    def auto_commit(self):
        db = self

        class _Ctx:
            def __enter__(self):
                return db

            def __exit__(self, *_exc):
                db.commits += 1
                return False

        return _Ctx()


def test_rotate_conversation_hands_off_fields(monkeypatch):
    from internal.service import assistant_agent_service as module
    from internal.service.context_segment_service import ContextSegmentService

    monkeypatch.setattr(module, "resolve_assistant_agent_app_id", lambda _db: uuid4())
    monkeypatch.setattr(
        ContextSegmentService,
        "latest_summary",
        lambda _self, _cid: "旧会话最新摘要",
    )

    old = SimpleNamespace(
        id=uuid4(),
        desktop_device_id="dev-1",
        fact_ledger={"items": [{"key": "称呼", "value": "小雅"}]},
        message_seq=300,
        is_deleted=False,
    )
    account = SimpleNamespace(
        id=uuid4(), assistant_agent_conversation_id=old.id
    )
    db = _FakeDb(account)
    service = module.AssistantAgentService(
        db=db,
        faiss_service=SimpleNamespace(),
        conversation_service=SimpleNamespace(),
        redis_client=SimpleNamespace(),
    )

    new_conv = service._rotate_conversation(
        account, old, {"summary_max_chars": 1600}
    )

    assert new_conv.previous_conversation_id == old.id
    assert new_conv.handoff_summary == "旧会话最新摘要"
    assert new_conv.desktop_device_id == "dev-1"
    assert new_conv.fact_ledger["items"][0]["value"] == "小雅"
    assert account.assistant_agent_conversation_id == new_conv.id
    assert db.commits == 1
