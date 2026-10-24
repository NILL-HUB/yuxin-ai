"""阶段 0：工作流工具调用名生成与校验。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ValidateErrorException
from internal.service.workflow_service import WorkflowService


class _QueryStub:
    def __init__(self, results, session):
        self._results = results
        self._session = session

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        value = self._results[self._session.index]
        self._session.index += 1
        return value


class _SessionStub:
    def __init__(self, results):
        self._results = list(results)
        self.index = 0

    def query(self, _model):
        return _QueryStub(self._results, self)


def _service(results):
    service = WorkflowService.__new__(WorkflowService)
    service.db = SimpleNamespace(session=_SessionStub(results))
    return service


def test_normalize_generates_name_from_workflow_name():
    service = _service([None])

    name = service._normalize_tool_call_name("", account_id=uuid4(), fallback_name="Report Export")

    assert name == "Report_Export"


def test_normalize_rejects_invalid_explicit_name():
    service = _service([])

    with pytest.raises(ValidateErrorException):
        service._normalize_tool_call_name("bad-name", account_id=uuid4())


def test_normalize_accepts_valid_explicit_name():
    service = _service([])

    assert service._normalize_tool_call_name("wf_report", account_id=uuid4()) == "wf_report"


def test_normalize_appends_suffix_on_conflict():
    service = _service([object(), None])

    name = service._normalize_tool_call_name("", account_id=uuid4(), fallback_name="report")

    assert name.startswith("report_")
    assert len(name) <= 40
    assert name != "report"


def test_normalize_falls_back_when_no_usable_chars():
    service = _service([None])

    name = service._normalize_tool_call_name("", account_id=uuid4(), fallback_name="  报表  ")

    assert name.startswith("wf_")
    assert len(name) == 11
