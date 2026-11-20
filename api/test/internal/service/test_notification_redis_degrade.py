"""通知列表在 Redis 不可用时降级为空列表（不 500）。"""

from uuid import uuid4

from internal.service import notification_service as module


def test_degrades_to_empty_when_redis_fails(monkeypatch):
    monkeypatch.setattr(
        module.NotificationService,
        "_load_user_notifications",
        lambda self, user_id, notification_type: (_ for _ in ()).throw(
            ConnectionError("Connection refused")
        ),
    )
    service = module.NotificationService()
    items, total = service.get_user_notifications(uuid4(), limit=10, offset=0)
    assert items == []
    assert total == 0


def test_returns_slice_when_redis_ok(monkeypatch):
    payload = [object() for _ in range(3)]
    monkeypatch.setattr(
        module.NotificationService,
        "_load_user_notifications",
        lambda self, user_id, notification_type: list(payload),
    )
    service = module.NotificationService()
    items, total = service.get_user_notifications(uuid4(), limit=2, offset=1)
    assert total == 3
    assert items == payload[1:3]
