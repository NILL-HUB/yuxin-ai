"""WorkItem 状态机与授权快照单元测试。"""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from internal.exception import FailException, NotFoundException
from internal.model import AccountSetting, ToolGovernancePolicy, UserToolGrant
from internal.service.mandate_service import MandateService
from internal.service.work_item_service import (
    STATE_DONE,
    STATE_REVIEW,
    STATE_RUNNING,
    STATE_WAITING_PERSON,
    WorkItemService,
)


@contextmanager
def _auto_commit():
    yield


def _work_item_service(row=None):
    service = WorkItemService.__new__(WorkItemService)
    service.db = MagicMock()
    service.redis_client = MagicMock()
    service.db.auto_commit.side_effect = _auto_commit
    query = service.db.session.query.return_value
    query.filter.return_value.with_for_update.return_value.first.return_value = row
    query.get.return_value = row
    return service


def _row(state=STATE_WAITING_PERSON):
    return SimpleNamespace(
        id="w1",
        owner_account_id="account-1",
        state=state,
        summary="",
        last_report=None,
        assignment={},
        resume={},
        ended_at=None,
    )


class TestWorkItemTransition:
    def test_legal_transition_writes_event(self):
        row = _row(STATE_WAITING_PERSON)
        service = _work_item_service(row)

        result = service.transition("w1", STATE_DONE, "用户已确认", actor_type="user")

        assert result is row
        assert row.state == STATE_DONE
        service.db.session.add.assert_called_once()
        event = service.db.session.add.call_args.args[0]
        assert event.from_state == STATE_WAITING_PERSON
        assert event.to_state == STATE_DONE
        assert event.actor_type == "user"

    def test_illegal_transition_raises(self):
        row = _row(STATE_DONE)
        service = _work_item_service(row)

        with pytest.raises(FailException):
            service.transition("w1", STATE_RUNNING, "不能从终态恢复")

    def test_report_maps_ready_to_review(self):
        service = _work_item_service(_row(STATE_RUNNING))
        service.transition = MagicMock(return_value=_row(STATE_REVIEW))

        service.report("w1", "ready", summary="结果已就绪")

        args, kwargs = service.transition.call_args
        assert args[1] == STATE_REVIEW
        assert kwargs["summary"] == "结果已就绪"

    def test_get_for_account_rejects_other_owner(self):
        row = _row()
        service = _work_item_service(row)
        service.get = MagicMock(return_value=row)

        assert service.get_for_account("w1", "account-1") is row
        with pytest.raises(NotFoundException):
            service.get_for_account("w1", "account-2")


class TestMandate:
    def _service(self, *, governance=None, grants=None, tool_grants=None):
        service = MandateService.__new__(MandateService)
        service.db = MagicMock()
        governance = governance or []
        grants = grants or SimpleNamespace(
            grant_read=True,
            grant_local_write=True,
            grant_external_send=False,
            grant_spend_money=False,
            grant_delete=False,
        )
        tool_grants = tool_grants or []

        def _query(model):
            query = MagicMock()
            if model is ToolGovernancePolicy:
                query.order_by.return_value.all.return_value = governance
            elif model is UserToolGrant:
                query.filter.return_value.order_by.return_value.all.return_value = tool_grants
            elif model is AccountSetting:
                query.filter.return_value.first.return_value = grants
            return query

        service.db.session.query.side_effect = _query
        return service

    def test_policy_version_is_deterministic(self):
        service = self._service(
            governance=[
                SimpleNamespace(
                    tool_id="delete_user",
                    tool_name="delete_user",
                    enabled=True,
                    require_confirmation=True,
                    risk_level="high",
                    updated_at=datetime(2026, 11, 3, tzinfo=UTC),
                )
            ]
        )
        assert service.policy_version("a") == service.policy_version("a")

    def test_policy_version_changes_when_governance_changes(self):
        service = self._service()
        first = service.policy_version("a")
        service = self._service(
            governance=[
                SimpleNamespace(
                    tool_id="delete_user",
                    tool_name="delete_user",
                    enabled=True,
                    require_confirmation=True,
                    risk_level="high",
                    updated_at=datetime(2026, 11, 3, tzinfo=UTC),
                )
            ]
        )
        assert service.policy_version("a") != first

    def test_revalidate_rejects_expired_and_policy_change(self):
        service = self._service()
        service.policy_version = MagicMock(return_value="v2")
        mandate = SimpleNamespace(
            owner_account_id="a",
            policy_version="v1",
            revoked_at=None,
            expires_at=None,
            revoke_reason="",
        )
        assert service.revalidate(mandate).allowed is False

        mandate.policy_version = "v2"
        mandate.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
        assert service.revalidate(mandate).allowed is False

        mandate.expires_at = None
        mandate.revoked_at = datetime.now(UTC).replace(tzinfo=None)
        assert service.revalidate(mandate).allowed is False

        mandate.revoked_at = None
        assert service.revalidate(mandate).allowed is True
