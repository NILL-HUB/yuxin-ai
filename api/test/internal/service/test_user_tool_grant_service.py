"""用户级「以后不再询问」授权存取。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from internal.exception import FailException
from internal.service.user_tool_grant_service import UserToolGrantService


def _service():
    service = UserToolGrantService.__new__(UserToolGrantService)
    service.db = MagicMock()
    service.create = MagicMock(side_effect=lambda model, **kw: SimpleNamespace(**kw))
    service.update = MagicMock()
    service.delete = MagicMock()
    return service


def test_grant_requires_account_and_tool():
    service = _service()
    with pytest.raises(FailException):
        service.grant("", "x", "read")
    with pytest.raises(FailException):
        service.grant("a", "", "read")


def test_grant_creates_then_updates_existing():
    service = _service()
    service.db.session.query.return_value.filter.return_value.first.return_value = None

    service.grant("a", "send_email", "external_send", source="card", reason="勾选记住")
    service.create.assert_called_once()

    existing = SimpleNamespace(consequence="external_send", source="card", reason="old")
    service.db.session.query.return_value.filter.return_value.first.return_value = existing
    service.grant("a", "send_email", "external_send", source="natural_language", reason="说的")

    assert service.update.call_args.args[0] is existing
    assert service.update.call_args.kwargs["source"] == "natural_language"


def test_has_grant_and_revoke():
    service = _service()
    row = SimpleNamespace(tool_name="send_email")
    service.db.session.query.return_value.filter.return_value.first.return_value = row

    assert service.has_grant("a", "send_email") is True
    assert service.revoke("a", "send_email") is True
    service.delete.assert_called_once_with(row)


def test_revoke_missing_returns_false():
    service = _service()
    service.db.session.query.return_value.filter.return_value.first.return_value = None

    assert service.revoke("a", "send_email") is False
