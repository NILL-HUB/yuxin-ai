"""位置过滤顺序守卫：`device_scope` 必须在「取最近 N 条消息」之前生效。

回归背景（2026-11-17）：`get_recent_conversations` 原先先取最近 N 条消息、再按
`desktop_device_id` 过滤会话。云端会话多且更新频繁时，设备上的旧会话会被挤出
扫描窗口 → 位置入口显示「N 个会话」，点进去却是空列表（NILL 实测：设备 10 个会话
列表返回 0 条）。修复方式是在消息查询阶段 join conversation 并应用位置条件。
"""
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from internal.entity.conversation_entity import InvokeFrom
from internal.model import Conversation, Message
from internal.service.conversation_service import ConversationService


class _RecordingQuery:
    def __init__(self, rows=None):
        self.joins = []
        self.filters = []
        self._rows = rows or []

    def join(self, target, *_args, **_kwargs):
        self.joins.append(target)
        return self

    def filter(self, *conditions, **_kwargs):
        self.filters.extend(conditions)
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def all(self):
        return self._rows


class _RecordingSession:
    def __init__(self, message_query, conversation_query):
        self._message_query = message_query
        self._conversation_query = conversation_query

    def query(self, model):
        if model is Message:
            return self._message_query
        if model is Conversation:
            return self._conversation_query
        return _RecordingQuery([])


def _service_with(session) -> ConversationService:
    service = ConversationService(db=SimpleNamespace(session=session))
    service._running_conversation_ids = lambda _ids: set()
    return service


def test_device_scope_is_applied_to_message_query_before_truncation():
    account_id = uuid4()
    now = datetime(2026, 3, 1, tzinfo=UTC)
    conversation = SimpleNamespace(
        id=uuid4(),
        name="设备会话",
        created_by=account_id,
        is_deleted=False,
        created_at=now,
        invoke_from=None,
        desktop_device_id="dev-1",
        is_pinned=False,
    )
    message = SimpleNamespace(
        id=uuid4(),
        conversation_id=conversation.id,
        invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
        app_id=None,
        query="你好",
        answer="你好",
        created_at=now,
    )

    message_query = _RecordingQuery([message])
    conversation_query = _RecordingQuery([conversation])
    service = _service_with(_RecordingSession(message_query, conversation_query))
    account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=conversation.id)

    results = service.get_recent_conversations(account, limit=20, device_scope="dev-1")

    # 1) 消息查询阶段就 join 了 conversation（否则设备旧会话会被挤出扫描窗口）
    assert Conversation in message_query.joins
    # 2) 消息查询带上了 desktop_device_id 条件
    assert any("desktop_device_id" in str(condition) for condition in message_query.filters)
    # 3) 结果仍按位置返回
    assert len(results) == 1
    assert results[0]["desktop_device_id"] == "dev-1"


def test_no_device_scope_keeps_mixed_query_unchanged():
    account_id = uuid4()
    now = datetime(2026, 3, 1, tzinfo=UTC)
    conversation = SimpleNamespace(
        id=uuid4(),
        name="云端会话",
        created_by=account_id,
        is_deleted=False,
        created_at=now,
        invoke_from=None,
        desktop_device_id=None,
        is_pinned=False,
    )
    message = SimpleNamespace(
        id=uuid4(),
        conversation_id=conversation.id,
        invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
        app_id=None,
        query="你好",
        answer="你好",
        created_at=now,
    )

    message_query = _RecordingQuery([message])
    conversation_query = _RecordingQuery([conversation])
    service = _service_with(_RecordingSession(message_query, conversation_query))
    account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=conversation.id)

    results = service.get_recent_conversations(account, limit=20)

    assert Conversation in message_query.joins
    # 混排（未传位置）不追加位置条件，桌面端行为不变
    assert not any("desktop_device_id" in str(condition) for condition in message_query.filters)
    assert len(results) == 1


# ------------------------------------------------- 位置聚合的 online（同机归并）

class _PlacementQuery:
    """支持 placements 所需的 group_by / join / exists 查询桩。"""

    def __init__(self, *, rows=None, devices=None):
        self._rows = rows or []
        self._devices = devices or []

    def filter(self, *_args, **_kwargs):
        return self

    def group_by(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def exists(self):
        return True

    def all(self):
        return self._rows

    def in_(self, *_args, **_kwargs):  # pragma: no cover - 桩不参与真实查询
        return self


class _PlacementSession:
    def __init__(self, *, rows, first_query_devices, same_machine_devices):
        self._rows = rows
        self._first_query_devices = first_query_devices
        self._same_machine_devices = same_machine_devices
        self._device_queries = 0

    def query(self, model, *_args, **_kwargs):
        from internal.model import DesktopDevice

        if model is DesktopDevice:
            self._device_queries += 1
            devices = (
                self._first_query_devices
                if self._device_queries == 1
                else self._same_machine_devices
            )
            query = _PlacementQuery(devices=devices)
            query.all = lambda: devices  # type: ignore[method-assign]
            return query
        # 会话聚合是多列查询（Conversation.desktop_device_id, count, max），
        # 不能按 Conversation 类判定，直接返回聚合行。
        return _PlacementQuery(rows=self._rows)


def test_placements_marks_old_device_online_when_same_machine_is_online():
    """换安装形态/重装后旧 device_id 被解绑、机器以新身份在线：
    位置聚合必须判在线，否则会话分组显示「离线 · 历史可观」（2026-12-03 实测）。"""
    from datetime import datetime

    from internal.model import DesktopDevice
    from internal.service.desktop_device_service import _utcnow_naive

    account = SimpleNamespace(id=uuid4())
    rows = [
        SimpleNamespace(desktop_device_id="old-device", conv_count=81, last_active_at=datetime(2026, 12, 2)),
    ]
    old = DesktopDevice(
        device_id="old-device",
        account_id=account.id,
        machine_key="win|win32|x64",
        name="WIN-SKJR7V57HO7",
        bridge_origin="http://h:1",
        bridge_token_encrypted="x",
        status="revoked",
        last_seen_at=datetime(2026, 11, 27),
    )
    new = DesktopDevice(
        device_id="new-device",
        account_id=account.id,
        machine_key="win|win32|x64",
        name="WIN-SKJR7V57HO7",
        bridge_origin="http://h:2",
        bridge_token_encrypted="x",
        status="online",
        last_seen_at=_utcnow_naive(),
    )
    session = _PlacementSession(
        rows=rows, first_query_devices=[old], same_machine_devices=[new, old]
    )
    service = ConversationService(db=SimpleNamespace(session=session))

    placements = service.get_conversation_placements(account)

    assert len(placements) == 1
    assert placements[0]["type"] == "device"
    assert placements[0]["online"] is True
    assert placements[0]["machine_key"] == "win|win32|x64"


def test_placements_marks_device_offline_when_no_online_machine():
    from datetime import datetime

    from internal.model import DesktopDevice

    account = SimpleNamespace(id=uuid4())
    rows = [
        SimpleNamespace(desktop_device_id="old-device", conv_count=3, last_active_at=datetime(2026, 12, 2)),
    ]
    old = DesktopDevice(
        device_id="old-device",
        account_id=account.id,
        machine_key="win|win32|x64",
        name="WIN-SKJR7V57HO7",
        bridge_origin="http://h:1",
        bridge_token_encrypted="x",
        status="revoked",
        last_seen_at=datetime(2026, 11, 27),
    )
    session = _PlacementSession(rows=rows, first_query_devices=[old], same_machine_devices=[old])
    service = ConversationService(db=SimpleNamespace(session=session))

    placements = service.get_conversation_placements(account)

    assert placements[0]["online"] is False


def test_placements_end_to_end_with_real_session(app):
    """真实 DB 端到端：旧 device_id 已解绑、同机新身份在线 → 位置聚合判在线。

    这是「解绑了还说离线」的完整回归：不 mock 查询，直接写 desktop_device 与
    conversation，再走 get_conversation_placements。
    """
    from uuid import uuid4 as _uuid4

    from internal.model import Account, App, Conversation, DesktopDevice
    from internal.service.desktop_device_service import _utcnow_naive
    from pkg.sqlalchemy import SQLAlchemy
    from sqlalchemy import text

    with app.app_context():
        from app.http.module import injector

        db = injector.get(SQLAlchemy)
        account = Account(
            id=_uuid4(),
            name="placement-e2e",
            username=f"placement-{_uuid4().hex[:8]}",
            email=f"placement-{_uuid4().hex[:8]}@example.invalid",
            status="active",
        )
        db.session.add(account)
        db.session.flush()
        machine = "e2e-machine|win32|x64"
        # 旧身份：已解绑，承载历史会话
        db.session.add(
            DesktopDevice(
                account_id=account.id,
                device_id="e2e-old-device",
                machine_key=machine,
                name="E2E-PC",
                platform="win32",
                arch="x64",
                bridge_origin="http://h:1",
                bridge_token_encrypted="x",
                is_default=False,
                status="revoked",
                last_seen_at=_utcnow_naive(),
            )
        )
        # 新身份：同机在线
        db.session.add(
            DesktopDevice(
                account_id=account.id,
                device_id="e2e-new-device",
                machine_key=machine,
                name="E2E-PC",
                platform="win32",
                arch="x64",
                bridge_origin="http://h:2",
                bridge_token_encrypted="x",
                is_default=True,
                status="online",
                last_seen_at=_utcnow_naive(),
            )
        )
        app_row = App(account_id=account.id, name="e2e-app", description="", status="published")
        db.session.add(app_row)
        db.session.flush()
        conversation = Conversation(
            app_id=app_row.id,
            name="旧设备会话",
            created_by=account.id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            desktop_device_id="e2e-old-device",
        )
        db.session.add(conversation)
        db.session.flush()
        db.session.add(
            Message(
                conversation_id=conversation.id,
                app_id=app_row.id,
                created_by=account.id,
                invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                query="你好",
                answer="你好",
                status="normal",
            )
        )
        db.session.commit()
        try:
            service = ConversationService(db=db)
            placements = service.get_conversation_placements(account)
            device_items = [item for item in placements if item["type"] == "device"]
            assert len(device_items) == 1
            # 关键断言：旧 device_id 被解绑，但同机新身份在线 → 判在线
            assert device_items[0]["online"] is True
            assert device_items[0]["machine_key"] == machine

            # 设备列表默认不返回已解绑的旧身份
            from internal.service.desktop_device_service import DesktopDeviceService

            listed = DesktopDeviceService(db=db).list_devices(account.id)
            assert [row["device_id"] for row in listed] == ["e2e-new-device"]
        finally:
            db.session.execute(text("DELETE FROM message WHERE conversation_id = :id"), {"id": conversation.id})
            db.session.execute(text("DELETE FROM conversation WHERE id = :id"), {"id": conversation.id})
            db.session.execute(text("DELETE FROM app WHERE id = :id"), {"id": app_row.id})
            db.session.execute(text("DELETE FROM desktop_device WHERE account_id = :id"), {"id": account.id})
            db.session.execute(text("DELETE FROM account WHERE id = :id"), {"id": account.id})
            db.session.commit()
