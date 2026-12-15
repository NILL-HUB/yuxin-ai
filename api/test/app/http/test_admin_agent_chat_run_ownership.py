"""管理端 run 端点属主校验（admin_agent 运行只允许发起管理员访问）。

- 非 `admin:` 前缀的 run（用户域 / admin_debug）沿用原行为：管理员可排障；
- `admin_agent` run 的 account_id=`admin:<id>`：只允许同一管理员读取状态、订阅帧、停止。
"""
import asyncio
from uuid import uuid4

import app.http.asgi_app as asgi_app
from app.http import support
from app.http.admin_routes_1 import register_routes

register_routes(asgi_app.quart_app)


def _admin_ctx(admin_id):
    async def _fake(permission_code=None):
        return {
            "id": str(admin_id),
            "roles": ["operator"],
            "permissions": ["admin:access", "agent_pool:manage"],
        }, None

    return _fake


def test_admin_chat_runs_route_has_rbac_mapping():
    """管理端 run 端点必须登记权限映射（全局门禁 fail-closed 会先拦未登记路径）。"""
    from app.http import support

    assert support._admin_route_permission("GET", "/admin/chat-runs/x") == "admin:access"
    assert support._admin_route_permission("GET", "/admin/chat-runs/x/stream") == "admin:access"
    assert support._admin_route_permission("POST", "/admin/chat-runs/x/stop") == "admin:access"


class _StubRunService:
    def __init__(self, status):
        self._status = status
        self.cancel_calls = []

    def get(self, run_id):
        return dict(self._status) if str(run_id) == str(self._status.get("run_id")) else None

    def iter_frames(self, run_id, after=0):
        yield "event: answer\ndata:{\"answer\":\"ok\"}\n\n"

    def request_cancel(self, run_id):
        self.cancel_calls.append(str(run_id))
        return self._status


def _wire(monkeypatch, admin_id, run_service):
    monkeypatch.setattr(support, "_resolve_admin_permission", _admin_ctx(admin_id))
    monkeypatch.setattr(support, "_get_service", lambda cls: run_service)


def _run(coro):
    return asyncio.run(coro)


def _status(owner_admin_id=None, account_id=None):
    run_id = uuid4()
    if account_id is None:
        account_id = f"admin:{owner_admin_id}" if owner_admin_id else str(uuid4())
    return {
        "run_id": str(run_id),
        "entry_kind": "admin_agent" if owner_admin_id else "admin_debug",
        "account_id": account_id,
        "status": "running",
    }


def test_admin_agent_run_status_forbidden_for_other_admin(monkeypatch):
    owner = uuid4()
    other = uuid4()
    status = _status(owner_admin_id=owner)
    service = _StubRunService(status)
    _wire(monkeypatch, other, service)

    async def _go():
        client = asgi_app.quart_app.test_client()
        return await client.get(f"/admin/chat-runs/{status['run_id']}")

    resp = _run(_go())
    assert resp.status_code == 403


def test_admin_agent_run_stream_forbidden_for_other_admin(monkeypatch):
    owner = uuid4()
    status = _status(owner_admin_id=owner)
    _wire(monkeypatch, uuid4(), _StubRunService(status))

    async def _go():
        client = asgi_app.quart_app.test_client()
        return await client.get(f"/admin/chat-runs/{status['run_id']}/stream")

    resp = _run(_go())
    assert resp.status_code == 403


def test_admin_agent_run_stop_forbidden_for_other_admin(monkeypatch):
    owner = uuid4()
    status = _status(owner_admin_id=owner)
    service = _StubRunService(status)
    _wire(monkeypatch, uuid4(), service)

    async def _go():
        client = asgi_app.quart_app.test_client()
        return await client.post(f"/admin/chat-runs/{status['run_id']}/stop")

    resp = _run(_go())
    assert resp.status_code == 403
    assert service.cancel_calls == []


def test_admin_agent_run_owner_can_read_stream_and_stop(monkeypatch):
    owner = uuid4()
    status = _status(owner_admin_id=owner)
    service = _StubRunService(status)
    _wire(monkeypatch, owner, service)

    async def _go():
        client = asgi_app.quart_app.test_client()
        status_resp = await client.get(f"/admin/chat-runs/{status['run_id']}")
        stream_resp = await client.get(f"/admin/chat-runs/{status['run_id']}/stream")
        stop_resp = await client.post(f"/admin/chat-runs/{status['run_id']}/stop")
        return status_resp, stream_resp, stop_resp

    status_resp, stream_resp, stop_resp = _run(_go())
    assert status_resp.status_code == 200
    assert stream_resp.status_code == 200
    assert stream_resp.mimetype == "text/event-stream"
    assert stop_resp.status_code == 200
    assert service.cancel_calls == [status["run_id"]]


def test_legacy_admin_debug_run_remains_accessible_to_other_admin(monkeypatch):
    status = _status(account_id=str(uuid4()))
    _wire(monkeypatch, uuid4(), _StubRunService(status))

    async def _go():
        client = asgi_app.quart_app.test_client()
        return await client.get(f"/admin/chat-runs/{status['run_id']}")

    resp = _run(_go())
    assert resp.status_code == 200
