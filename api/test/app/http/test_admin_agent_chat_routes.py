"""管理端 Agent 对话路由测试。

只验证接线：
- 权限映射（chat POST → agent_pool:manage；会话/消息 GET → agent_pool:read）；
- `/admin/agents/<id>/chat` 提交 `admin_agent` run（entry_payload 带 agent/admin 标识，
  conversation_id 归一化为 UUID 字符串，account_id 为 `admin:<id>`）并返回 run 帧流；
- 非法 body 参数（conversation_id 非 UUID）在路由直接 400，不创建 run。
"""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import app.http.asgi_app as asgi_app
from app.http import support
from app.http.admin_routes_7 import register_routes

register_routes(asgi_app.quart_app)


def _admin_ctx(admin_id, permissions):
    async def _fake(permission_code=None):
        return {"id": str(admin_id), "roles": ["operator"], "permissions": list(permissions)}, None

    return _fake


class _StubRunDispatcher:
    def __init__(self, error=None):
        self.calls = []
        self._error = error

    def dispatch(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return "run-1"


class _StubRunService:
    def __init__(self, frames=None):
        self.calls = []
        self._frames = frames or ['event: end\ndata:{}\n\n']

    def iter_frames(self, run_id, after=0):
        self.calls.append(("iter_frames", run_id, after))
        return iter(self._frames)


class _StubAgentService:
    """`get_agent` 归属校验替身。

    - 默认返回一个真值 Agent 对象（表示存在且属主合法）；
    - 显式传 ``agent=None`` 表示 Agent 不存在（服务契约：不存在返回 None）；
    - ``error`` 非空时上抛（非属主 → PermissionError）。
    """

    _UNSET = object()

    def __init__(self, error=None, agent=_UNSET):
        self.calls = []
        self._error = error
        self._agent = (
            SimpleNamespace(id=uuid4()) if agent is _StubAgentService._UNSET else agent
        )

    def get_agent(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._agent


class _StubConversationService:
    def __init__(self, rows=None, error=None):
        self.calls = []
        self._rows = rows or []
        self._error = error

    def list_conversations(self, **kwargs):
        self.calls.append(("list_conversations", kwargs))
        return self._rows

    def get_conversation(self, conversation_id, **kwargs):
        self.calls.append(("get_conversation", {"conversation_id": conversation_id, **kwargs}))
        if self._error is not None:
            raise self._error

    def list_messages(self, **kwargs):
        self.calls.append(("list_messages", kwargs))
        return self._rows


def _wire(monkeypatch, admin_id, permissions, svc):
    monkeypatch.setattr(support, "_resolve_admin_permission", _admin_ctx(admin_id, permissions))
    monkeypatch.setattr(support, "_get_service", lambda cls: svc)
    return svc


def _wire_multi(monkeypatch, admin_id, permissions, services):
    """按类名分发替身（多服务路由用：Agent 归属校验 + 会话服务）。"""
    monkeypatch.setattr(
        support, "_resolve_admin_permission", _admin_ctx(admin_id, permissions)
    )

    def _get(cls):
        return services[cls.__name__]

    monkeypatch.setattr(support, "_get_service", _get)
    return services


def _run(coro):
    return asyncio.run(coro)


class TestPermissionMapping:
    def test_chat_maps_to_manage(self):
        assert (
            support._admin_route_permission(
                "POST", f"/admin/agents/{uuid4()}/chat"
            )
            == "agent_pool:manage"
        )

    def test_conversations_maps_to_read(self):
        assert (
            support._admin_route_permission(
                "GET", f"/admin/agents/{uuid4()}/conversations"
            )
            == "agent_pool:read"
        )


class TestChatEndpoint:
    def test_chat_dispatches_admin_agent_run(self, monkeypatch):
        admin_id = uuid4()
        agent_id = uuid4()
        dispatcher = _StubRunDispatcher()
        run_service = _StubRunService()
        _wire_multi(
            monkeypatch,
            admin_id,
            ["agent_pool:manage"],
            {
                "ChatRunDispatchService": dispatcher,
                "ChatRunService": run_service,
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.post(
                f"/admin/agents/{agent_id}/chat", json={"query": "看看现状"}
            )

        resp = _run(_go())

        assert resp.status_code == 200
        assert resp.mimetype == "text/event-stream"
        assert len(dispatcher.calls) == 1
        call = dispatcher.calls[0]
        assert call["entry_kind"] == "admin_agent"
        assert call["account_id"] == f"admin:{admin_id}"
        assert call["query"] == "看看现状"
        assert call["dispatch_source"] == "admin_agent_chat"
        assert call["entry_payload"]["agent_id"] == str(agent_id)
        assert call["entry_payload"]["admin_user_id"] == str(admin_id)
        assert run_service.calls == [("iter_frames", "run-1", 0)]

    def test_chat_normalizes_conversation_id_to_uuid_string(self, monkeypatch):
        """续聊时 body 的 conversation_id 必须归一化为 UUID 字符串交给 run。

        worker 侧再转 UUID（`_build_stream`），避免直接透传脏串。
        """
        conversation_id = uuid4()
        dispatcher = _StubRunDispatcher()
        run_service = _StubRunService()
        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:manage"],
            {
                "ChatRunDispatchService": dispatcher,
                "ChatRunService": run_service,
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.post(
                f"/admin/agents/{uuid4()}/chat",
                json={"query": "继续", "conversation_id": str(conversation_id)},
            )

        resp = _run(_go())

        assert resp.status_code == 200
        call = dispatcher.calls[0]
        assert call["conversation_id"] == str(conversation_id)
        assert call["entry_payload"]["conversation_id"] == str(conversation_id)

    def test_chat_rejects_illegal_conversation_id_with_400(self, monkeypatch):
        dispatcher = _StubRunDispatcher()
        run_service = _StubRunService()
        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:manage"],
            {
                "ChatRunDispatchService": dispatcher,
                "ChatRunService": run_service,
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.post(
                f"/admin/agents/{uuid4()}/chat",
                json={"query": "继续", "conversation_id": "not-a-uuid"},
            )

        resp = _run(_go())

        assert resp.status_code == 400
        assert dispatcher.calls == [], "非法参数不得创建 run"

    def test_chat_returns_503_when_dispatch_fails(self, monkeypatch):
        dispatcher = _StubRunDispatcher(error=RuntimeError("broker down"))
        run_service = _StubRunService()
        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:manage"],
            {
                "ChatRunDispatchService": dispatcher,
                "ChatRunService": run_service,
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.post(
                f"/admin/agents/{uuid4()}/chat", json={"query": "看看现状"}
            )

        resp = _run(_go())

        assert resp.status_code == 503
        body = _run(resp.get_json())
        assert body["code"] == "service_unavailable"


class TestConversationsEndpoint:
    def test_lists_conversations_after_ownership_check(self, monkeypatch):
        admin_id = uuid4()
        agent_id = uuid4()
        rows = [
            SimpleNamespace(
                id=uuid4(),
                admin_agent_id=agent_id,
                title="看看现状",
                created_at=datetime(2026, 1, 1),
                updated_at=datetime(2026, 1, 2),
            )
        ]
        agent_svc = _StubAgentService()
        conv_svc = _StubConversationService(rows=rows)
        _wire_multi(
            monkeypatch,
            admin_id,
            ["agent_pool:read"],
            {
                "AdminAgentService": agent_svc,
                "AdminAgentConversationService": conv_svc,
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.get(f"/admin/agents/{agent_id}/conversations")

        resp = _run(_go())
        body = _run(resp.get_json())

        assert resp.status_code == 200
        assert len(body["data"]["items"]) == 1
        assert body["data"]["items"][0]["title"] == "看看现状"
        # 归属校验必须先于查询，且 admin_user_id 为 UUID
        assert agent_svc.calls[0]["agent_id"] == agent_id
        assert isinstance(agent_svc.calls[0]["admin_user_id"], UUID)
        assert conv_svc.calls[0][0] == "list_conversations"

    def test_conversations_returns_403_for_non_owner(self, monkeypatch):
        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:read"],
            {
                "AdminAgentService": _StubAgentService(
                    error=PermissionError("仅创建者可使用该 Agent")
                ),
                "AdminAgentConversationService": _StubConversationService(),
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.get(f"/admin/agents/{uuid4()}/conversations")

        resp = _run(_go())

        assert resp.status_code == 403

    def test_conversations_returns_404_when_agent_missing(self, monkeypatch):
        """Agent 不存在：`get_agent` 返回 None 时必须 404，而非 200 空列表。

        `AdminAgentService.get_agent` 对不存在**返回 None 而非抛错**，若不显式
        判空，路由会继续 list_conversations 并返回 200 + 空 items，与文档
        「不存在 404」契约不符。
        """
        conv_svc = _StubConversationService()
        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:read"],
            {
                "AdminAgentService": _StubAgentService(agent=None),
                "AdminAgentConversationService": conv_svc,
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.get(f"/admin/agents/{uuid4()}/conversations")

        resp = _run(_go())

        assert resp.status_code == 404
        assert conv_svc.calls == [], "Agent 不存在不得查询会话"


class TestMessagesEndpoint:
    def test_lists_messages_after_conversation_ownership_check(self, monkeypatch):
        conversation_id = uuid4()
        rows = [
            SimpleNamespace(
                id=uuid4(),
                role="user",
                content="看看现状",
                tool_calls=[],
                created_at=datetime(2026, 1, 1),
            )
        ]
        conv_svc = _StubConversationService(rows=rows)
        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:read"],
            {"AdminAgentConversationService": conv_svc},
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.get(f"/admin/agents/conversations/{conversation_id}/messages")

        resp = _run(_go())
        body = _run(resp.get_json())

        assert resp.status_code == 200
        assert body["data"]["items"][0]["role"] == "user"
        # 必须先 get_conversation（校验归属）再 list_messages
        assert [name for name, _ in conv_svc.calls] == ["get_conversation", "list_messages"]

    def test_messages_returns_404_when_conversation_missing(self, monkeypatch):
        from internal.exception import NotFoundException

        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:read"],
            {
                "AdminAgentConversationService": _StubConversationService(
                    error=NotFoundException("会话不存在")
                )
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.get(f"/admin/agents/conversations/{uuid4()}/messages")

        resp = _run(_go())

        assert resp.status_code == 404

    def test_messages_returns_403_for_foreign_admin(self, monkeypatch):
        from internal.exception import ForbiddenException

        _wire_multi(
            monkeypatch,
            uuid4(),
            ["agent_pool:read"],
            {
                "AdminAgentConversationService": _StubConversationService(
                    error=ForbiddenException("无权访问该会话")
                )
            },
        )

        async def _go():
            client = asgi_app.quart_app.test_client()
            return await client.get(f"/admin/agents/conversations/{uuid4()}/messages")

        resp = _run(_go())

        assert resp.status_code == 403
