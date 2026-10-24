"""纠正信号绑定：用户说「不对/重新」时，把标签回填到上一条回答的 episode。"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.memory.post_execution_hook import PostExecutionHook


def test_detect_correction_terms_returns_sorted_terms():
    assert PostExecutionHook.detect_correction_terms("不对，重新来一遍") == ["不对", "重新"]


def test_detect_correction_terms_empty_when_no_signal():
    assert PostExecutionHook.detect_correction_terms("帮我整理这张表格") == []


class _QueryStub:
    def __init__(self, previous):
        self._previous = previous

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._previous


class _SessionStub:
    def __init__(self, previous):
        self._previous = previous

    def query(self, *_args, **_kwargs):
        return _QueryStub(self._previous)


class _EpisodeServiceStub:
    def __init__(self, previous):
        self.db = SimpleNamespace(session=_SessionStub(previous))
        self.calls = []

    def mark_user_reaction(self, **kwargs):
        self.calls.append(kwargs)


def _install_injector(monkeypatch, service):
    import app.http.app as app_module

    monkeypatch.setattr(app_module.injector, "get", lambda _cls: service)


def test_record_correction_binds_previous_message(monkeypatch):
    previous = SimpleNamespace(id=uuid4(), answer="上一轮回答")
    service = _EpisodeServiceStub(previous)
    _install_injector(monkeypatch, service)

    PostExecutionHook()._record_correction(
        user_id=str(uuid4()),
        query="不对，重新来",
        conversation_id=str(uuid4()),
        current_message_id=str(uuid4()),
    )

    assert len(service.calls) == 1
    call = service.calls[0]
    assert call["message_id"] == previous.id
    assert call["outcome"] == "unresolved"
    assert call["attribution"] == "result_unacceptable"
    assert call["reaction"]["correction"] is True
    assert call["reaction"]["correction_terms"] == ["不对", "重新"]
    assert call["reaction"]["corrected_answer_excerpt"] == "上一轮回答"


def test_record_correction_skips_when_no_signal(monkeypatch):
    service = _EpisodeServiceStub(SimpleNamespace(id=uuid4(), answer="x"))
    _install_injector(monkeypatch, service)

    PostExecutionHook()._record_correction(
        user_id=str(uuid4()),
        query="帮我导出报表",
        conversation_id=str(uuid4()),
        current_message_id=str(uuid4()),
    )

    assert service.calls == []


def test_record_correction_is_silent_when_previous_missing(monkeypatch):
    service = _EpisodeServiceStub(None)
    _install_injector(monkeypatch, service)

    PostExecutionHook()._record_correction(
        user_id=str(uuid4()),
        query="错了",
        conversation_id=str(uuid4()),
        current_message_id=str(uuid4()),
    )

    assert service.calls == []
