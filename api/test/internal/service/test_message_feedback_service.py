"""消息反馈：点赞/点踩记录与 task_episode 回填规则。"""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import NotFoundException
from internal.service.message_feedback_service import (
    FEEDBACK_NEGATIVE,
    FEEDBACK_POSITIVE,
    MessageFeedbackService,
)


class _QueryStub:
    def __init__(self, first_result):
        self._first_result = first_result

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._first_result


class _SessionStub:
    def __init__(self, results):
        self._results = list(results)
        self.added = []

    def query(self, _model):
        return _QueryStub(self._results.pop(0))

    def add(self, instance):
        self.added.append(instance)


@contextmanager
def _auto_commit():
    yield


def _service(results):
    session = _SessionStub(results)
    db = SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())
    return MessageFeedbackService(db), session


def _message(account_id, **kwargs):
    defaults = {
        "id": uuid4(),
        "conversation_id": uuid4(),
        "app_id": uuid4(),
        "created_by": account_id,
        "is_deleted": False,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _capture_episode(monkeypatch):
    captured = []

    def _mark(_self, **kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(
        "internal.service.task_episode_service.TaskEpisodeService.mark_user_reaction",
        _mark,
    )
    return captured


def test_negative_feedback_marks_episode_unresolved(monkeypatch):
    account = SimpleNamespace(id=uuid4())
    message = _message(account.id)
    service, session = _service([message, None])
    captured = _capture_episode(monkeypatch)

    result = service.submit(
        account=account,
        conversation_id=message.conversation_id,
        message_id=message.id,
        rating=FEEDBACK_NEGATIVE,
        reason="incomplete",
    )

    assert result["rating"] == FEEDBACK_NEGATIVE
    assert result["is_update"] is False
    assert len(session.added) == 1
    assert captured[0]["outcome"] == "unresolved"
    assert captured[0]["attribution"] == "result_unacceptable"
    assert captured[0]["reaction"]["feedback_reason"] == "incomplete"


def test_positive_feedback_marks_episode_resolved(monkeypatch):
    account = SimpleNamespace(id=uuid4())
    message = _message(account.id)
    service, _session = _service([message, None])
    captured = _capture_episode(monkeypatch)

    service.submit(
        account=account,
        conversation_id=message.conversation_id,
        message_id=message.id,
        rating=FEEDBACK_POSITIVE,
        reason="incorrect",  # 正反馈忽略原因
    )

    assert captured[0]["outcome"] == "resolved"
    assert captured[0]["reaction"]["feedback_reason"] == ""


def test_invalid_rating_rejected():
    account = SimpleNamespace(id=uuid4())
    service, _session = _service([])

    with pytest.raises(ValueError):
        service.submit(
            account=account,
            conversation_id=uuid4(),
            message_id=uuid4(),
            rating="meh",
        )


def test_invalid_reason_rejected():
    account = SimpleNamespace(id=uuid4())
    service, _session = _service([])

    with pytest.raises(ValueError):
        service.submit(
            account=account,
            conversation_id=uuid4(),
            message_id=uuid4(),
            rating=FEEDBACK_NEGATIVE,
            reason="whatever",
        )


def test_message_not_owned_rejected(monkeypatch):
    account = SimpleNamespace(id=uuid4())
    message = _message(uuid4())  # 属于别人
    service, _session = _service([message])

    with pytest.raises(NotFoundException):
        service.submit(
            account=account,
            conversation_id=message.conversation_id,
            message_id=message.id,
            rating=FEEDBACK_NEGATIVE,
        )


def test_same_user_can_change_rating_and_keeps_history(monkeypatch):
    from internal.model import MessageFeedback

    account = SimpleNamespace(id=uuid4())
    message = _message(account.id)
    existing = MessageFeedback()
    existing.id = uuid4()
    existing.rating = FEEDBACK_POSITIVE
    existing.reason = ""
    existing.comment = ""
    existing.extra = {"history": []}
    service, session = _service([message, existing])
    _capture_episode(monkeypatch)

    result = service.submit(
        account=account,
        conversation_id=message.conversation_id,
        message_id=message.id,
        rating=FEEDBACK_NEGATIVE,
        reason="incorrect",
    )

    assert result["is_update"] is True
    assert existing.rating == FEEDBACK_NEGATIVE
    assert existing.reason == "incorrect"
    assert existing.extra["history"] == [
        {"rating": FEEDBACK_POSITIVE, "reason": "", "at": existing.extra["updated_at"]}
    ]
