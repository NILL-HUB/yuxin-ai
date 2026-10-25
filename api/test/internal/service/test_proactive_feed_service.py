"""N1 主动动态（动态流 + 信任账本）单元测试。"""

from unittest.mock import MagicMock

import pytest

from internal.exception import FailException, NotFoundException
from internal.service.proactive_feed_service import ProactiveFeedService


def _service():
    service = ProactiveFeedService.__new__(ProactiveFeedService)
    service.db = MagicMock()
    service.create = MagicMock()
    service.update = MagicMock()
    return service


class TestPublish:
    def test_reason_is_required(self):
        """可解释性底线：没有「为什么找你」就不发布。"""
        assert _service().publish(account_id="a", kind="x", title="t", reason="") is None

    def test_should_dedupe_by_source(self):
        service = _service()
        existing = object()
        service.db.session.query.return_value.filter.return_value.first.return_value = existing

        result = service.publish(
            account_id="a",
            kind="x",
            title="t",
            reason="r",
            source_type="schedule_task_run",
            source_id="run-1",
        )

        assert result is existing
        service.create.assert_not_called()

    def test_should_create_when_source_is_new(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        created = object()
        service.create = MagicMock(return_value=created)

        result = service.publish(
            account_id="a",
            kind="x",
            title="t",
            reason="r",
            source_type="schedule_task_run",
            source_id="run-1",
        )

        assert result is created
        service.create.assert_called_once()

    def test_publish_forwards_delivery_level(self, monkeypatch):
        """发布即投递：显式等级一路透传给投递服务，不在本层解释。"""
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        created = MagicMock()
        service.create = MagicMock(return_value=created)
        calls = []
        monkeypatch.setattr(
            "internal.service.proactive_delivery_service.ProactiveDeliveryService.deliver",
            lambda self, item, level=None: calls.append((item, level)),
        )

        service.publish(
            account_id="a",
            kind="x",
            title="t",
            reason="r",
            delivery_level=3,
        )

        assert calls == [(created, 3)]

    def test_publish_defaults_delivery_level_to_payload(self, monkeypatch):
        """未显式指定等级时交给投递服务读 payload，避免两处各写一套默认值。"""
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        created = MagicMock()
        service.create = MagicMock(return_value=created)
        calls = []
        monkeypatch.setattr(
            "internal.service.proactive_delivery_service.ProactiveDeliveryService.deliver",
            lambda self, item, level=None: calls.append((item, level)),
        )

        service.publish(account_id="a", kind="x", title="t", reason="r")

        assert calls == [(created, None)]


class TestFeedback:
    def test_invalid_action_should_raise(self):
        with pytest.raises(FailException):
            _service().feedback("a", "id", "invalid")

    def test_missing_item_should_raise_not_found(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None

        with pytest.raises(NotFoundException):
            service.feedback("a", "id", "useful")

    def test_useful_should_update_and_write_trust_signal(self, monkeypatch):
        service = _service()
        item = MagicMock()
        item.kind = "schedule_result"
        item.title = "定时任务完成"
        service.db.session.query.return_value.filter.return_value.first.return_value = item
        service.update = MagicMock()
        signals = []
        monkeypatch.setattr(
            ProactiveFeedService,
            "_write_trust_signal",
            staticmethod(lambda it, action: signals.append(action)),
        )

        service.feedback("a", "id", "useful")

        service.update.assert_called_once()
        assert "status" in service.update.call_args.kwargs
        assert service.update.call_args.kwargs["status"] == "acted"
        assert signals == ["useful"]


class TestAggregation:
    def test_same_kind_within_hour_should_merge(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        target = MagicMock()
        target.payload = {"task_id": "old", "aggregated_count": 1}
        service._find_aggregate_target = MagicMock(return_value=target)
        service.update = MagicMock()

        result = service.publish(
            account_id="a",
            kind="schedule_result",
            title="任务完成",
            summary="最新结果",
            reason="你安排的任务完成了",
        )

        assert result is target
        service.create.assert_not_called()
        service.update.assert_called_once()
        kwargs = service.update.call_args.kwargs
        assert kwargs["payload"]["aggregated_count"] == 2
        assert "共 2 条同类结果" in kwargs["summary"]

    def test_system_kind_should_not_aggregate(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        service._find_aggregate_target = MagicMock()
        service.create = MagicMock(return_value="created")

        result = service.publish(
            account_id="a", kind="system", title="系统", reason="系统消息"
        )

        assert result == "created"
        service._find_aggregate_target.assert_not_called()

    def test_aggregate_can_be_disabled(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        service._find_aggregate_target = MagicMock()
        service.create = MagicMock(return_value="created")

        service.publish(
            account_id="a",
            kind="schedule_result",
            title="t",
            reason="r",
            aggregate=False,
        )

        service._find_aggregate_target.assert_not_called()
        service.create.assert_called_once()


class TestMarkRead:
    def test_unread_item_is_marked_read(self):
        service = _service()
        item = MagicMock()
        item.status = "unread"
        service._get_owned = MagicMock(return_value=item)

        result = service.mark_read("a", "id")

        assert result is item
        service.update.assert_called_once_with(item, status="read")

    def test_already_read_item_is_not_updated(self):
        service = _service()
        item = MagicMock()
        item.status = "read"
        service._get_owned = MagicMock(return_value=item)

        service.mark_read("a", "id")

        service.update.assert_not_called()


class TestStats:
    def test_user_scope_splits_shown_and_silent(self):
        service = _service()
        service.db.session.execute.return_value.fetchall.return_value = [
            ("feed", 3),
            ("silent", 2),
            ("confirm", 1),
        ]

        result = service.stats(account_id="a", days=7)

        assert result["scope"] == "user"
        assert result["total"] == 6
        assert result["silent"] == 2
        assert result["shown"] == 4

    def test_admin_scope_returns_global_fields(self):
        service = _service()
        service.db.session.execute.side_effect = [
            MagicMock(fetchall=lambda: [("feed", 3)]),
            MagicMock(scalar=lambda: 1),
            MagicMock(scalar=lambda: 2),
            MagicMock(fetchall=lambda: [("schedule_result", 3)]),
        ]

        result = service.stats(None, days=7)

        assert result["scope"] == "admin"
        assert result["total"] == 3
        assert result["shadow"] == 1
        assert result["active_users"] == 2
        assert result["by_kind"][0]["kind"] == "schedule_result"


class TestMarkAllRead:
    def test_marks_unread_and_commits(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.update.return_value = 3

        count = service.mark_all_read("a")

        assert count == 3
        service.db.session.commit.assert_called_once()

    def test_kind_filter_is_applied(self):
        service = _service()
        query = service.db.session.query.return_value
        query.filter.return_value.filter.return_value.update.return_value = 1

        assert service.mark_all_read("a", kind="goal_stalled") == 1
        assert query.filter.return_value.filter.call_count >= 1


class TestUnreadCount:
    def test_counts_only_unread_for_owner(self):
        """角标只反映「用户可见且未读」，影子与已读都不计入。"""
        service = _service()
        service.db.session.query.return_value.filter.return_value.count.return_value = 3

        assert service.unread_count("account-1") == 3
        service.db.session.query.assert_called_once()


class TestDismiss:
    def test_unread_or_read_item_is_dismissed(self):
        service = _service()
        item = MagicMock()
        item.status = "read"
        service._get_owned = MagicMock(return_value=item)

        result = service.dismiss("a", "id")

        assert result is item
        service.update.assert_called_once_with(item, status="dismissed")

    def test_already_processed_item_is_idempotent(self):
        service = _service()
        item = MagicMock()
        item.status = "acted"
        service._get_owned = MagicMock(return_value=item)

        service.dismiss("a", "id")

        service.update.assert_not_called()
