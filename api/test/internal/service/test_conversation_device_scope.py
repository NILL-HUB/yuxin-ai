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
