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


# ── 星级评分（1-5）──────────────────────────────────────────────


def _submit_with_score(monkeypatch, score, outcome_capture=None):
    account = SimpleNamespace(id=uuid4())
    message = _message(account.id)
    service, session = _service([message, None])
    captured = _capture_episode(monkeypatch)

    result = service.submit(
        account=account,
        conversation_id=message.conversation_id,
        message_id=message.id,
        score=score,
        comment="还不错" if score >= 3 else "不太行",
    )
    return result, session, captured


def test_score_2_is_negative_and_marks_unresolved(monkeypatch):
    result, session, captured = _submit_with_score(monkeypatch, 2)

    assert result["rating"] == "negative"
    assert result["score"] == 2
    assert session.added[0].score == 2
    assert session.added[0].comment == "不太行"
    assert captured[0]["outcome"] == "unresolved"
    assert captured[0]["reaction"]["score"] == 2


def test_score_3_is_neutral_and_keeps_outcome(monkeypatch):
    result, _session, captured = _submit_with_score(monkeypatch, 3)

    assert result["rating"] == "neutral"
    assert "outcome" not in captured[0]
    assert captured[0]["reaction"]["feedback"] == "neutral"


def test_score_5_is_positive_and_marks_resolved(monkeypatch):
    result, _session, captured = _submit_with_score(monkeypatch, 5)

    assert result["rating"] == "positive"
    assert captured[0]["outcome"] == "resolved"


def test_score_out_of_range_rejected():
    account = SimpleNamespace(id=uuid4())
    service, _session = _service([])

    with pytest.raises(ValueError):
        service.submit(
            account=account,
            conversation_id=uuid4(),
            message_id=uuid4(),
            score=6,
        )


def test_legacy_rating_path_still_works(monkeypatch):
    result, _session, captured = _submit_with_score(monkeypatch, 4)
    assert result["score"] == 4

    account = SimpleNamespace(id=uuid4())
    message = _message(account.id)
    service, session = _service([message, None])
    _capture_episode(monkeypatch)
    legacy = service.submit(
        account=account,
        conversation_id=message.conversation_id,
        message_id=message.id,
        rating="negative",
    )
    assert legacy["rating"] == "negative"
    assert legacy["score"] is None




class TestFeedbackEcho:
    """评价回显：只在「消息分页响应结构」出口还原，避免中间层丢字段。

    历史缺陷：service 侧已给消息挂 `feedback`，但响应 schema 未声明该字段，
    marshmallow dump 会静默丢弃 → 前端评价卡片永远显示「未评价」。
    """

    def test_attach_feedback_maps_by_message_id(self):
        from types import SimpleNamespace

        from internal.service.message_feedback_service import attach_feedback

        class _Query:
            def filter(self, *_args, **_kwargs):
                return self

            def all(self):
                return [
                    SimpleNamespace(
                        message_id="m-1", score=5, rating="positive", reason="", comment="好用"
                    )
                ]

        session = SimpleNamespace(query=lambda *_args, **_kwargs: _Query())
        messages = [
            SimpleNamespace(id="m-1"),
            SimpleNamespace(id="m-2"),
        ]

        attach_feedback(session, account_id="acc", messages=messages)

        assert messages[0].feedback["score"] == 5
        assert messages[1].feedback is None

    def test_response_schema_keeps_feedback_field(self):
        from types import SimpleNamespace
        from uuid import uuid4

        from internal.schema.conversation_schema import (
            GetConversationMessagesWithPageResp,
        )

        message = SimpleNamespace(
            id=uuid4(),
            conversation_id=uuid4(),
            invoke_from="assistant_agent",
            query="问题",
            image_urls=[],
            answer="回答",
            total_token_count=10,
            latency=1.0,
            agent_thoughts=[],
            suggested_questions=[],
            feedback={"score": 4, "rating": "positive", "reason": "", "comment": "不错"},
            created_at=__import__("datetime").datetime(2026, 1, 1),
        )

        payload = GetConversationMessagesWithPageResp().dump(message)

        assert payload["feedback"]["score"] == 4
