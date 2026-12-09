"""Admin 工作机/工作区运维端点（P1，2026-12-10）。

与 `admin_workspace_routes.py`（管理员工作台 BFF）无关——这里管的是
**会员的常驻 Linux 工作区**与承载它们的**专用工作机**。

权限：`agent_host:read`（查看）/ `agent_host:manage`（登记、编辑、探活、休眠、销毁）。

契约（响应统一 `{code, message, data}`，业务错误 HTTP 200 + 非 0 code）：
- GET    /admin/agent-hosts
- POST   /admin/agent-hosts
- PATCH  /admin/agent-hosts/<uuid:host_id>
- DELETE /admin/agent-hosts/<uuid:host_id>
- POST   /admin/agent-hosts/<uuid:host_id>/probe
- POST   /admin/agent-hosts/probe-all
- GET    /admin/agent-workspaces
- POST   /admin/agent-workspaces/<uuid:workspace_id>/stop
- POST   /admin/agent-workspaces/<uuid:workspace_id>/destroy
"""

from __future__ import annotations

from quart import request

_registered = False


def _int_arg(name: str, default: int) -> int:
    raw = request.args.get(name)
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    # ===================== 工作机 =====================

    @quart_app.get("/admin/agent-hosts")
    async def admin_agent_hosts_list():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:read")
        if err is not None:
            return err
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceService,
        )

        data = await a._to_thread(
            a._get_service(AdminAgentWorkspaceService).list_hosts
        )
        return a._ok(data)

    @quart_app.post("/admin/agent-hosts")
    async def admin_agent_hosts_create():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        payload = await request.get_json(silent=True) or {}
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceError,
            AdminAgentWorkspaceService,
        )

        try:
            data = await a._to_thread(
                a._get_service(AdminAgentWorkspaceService).create_host,
                payload=payload,
                admin_user_id=_admin_uuid(admin),
            )
        except AdminAgentWorkspaceError as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(data)

    @quart_app.patch("/admin/agent-hosts/<uuid:host_id>")
    async def admin_agent_hosts_update(host_id):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        payload = await request.get_json(silent=True) or {}
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceError,
            AdminAgentWorkspaceService,
        )

        try:
            data = await a._to_thread(
                a._get_service(AdminAgentWorkspaceService).update_host,
                host_id=host_id,
                payload=payload,
                admin_user_id=_admin_uuid(admin),
            )
        except AdminAgentWorkspaceError as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(data)

    @quart_app.delete("/admin/agent-hosts/<uuid:host_id>")
    async def admin_agent_hosts_delete(host_id):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceError,
            AdminAgentWorkspaceService,
        )

        try:
            data = await a._to_thread(
                a._get_service(AdminAgentWorkspaceService).delete_host,
                host_id=host_id,
                admin_user_id=_admin_uuid(admin),
            )
        except AdminAgentWorkspaceError as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(data)

    @quart_app.post("/admin/agent-hosts/probe-all")
    async def admin_agent_hosts_probe_all():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceService,
        )

        data = await a._to_thread(
            a._get_service(AdminAgentWorkspaceService).probe_all,
            admin_user_id=_admin_uuid(admin),
        )
        return a._ok(data)

    @quart_app.post("/admin/agent-hosts/<uuid:host_id>/probe")
    async def admin_agent_hosts_probe(host_id):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceError,
            AdminAgentWorkspaceService,
        )

        try:
            data = await a._to_thread(
                a._get_service(AdminAgentWorkspaceService).probe_host,
                host_id=host_id,
                admin_user_id=_admin_uuid(admin),
            )
        except AdminAgentWorkspaceError as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(data)

    # ===================== 工作区 =====================

    @quart_app.get("/admin/agent-workspaces")
    async def admin_agent_workspaces_list():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:read")
        if err is not None:
            return err
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceService,
        )

        data = await a._to_thread(
            a._get_service(AdminAgentWorkspaceService).list_workspaces,
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
            status=request.args.get("status") or "",
            keyword=request.args.get("keyword") or "",
        )
        return a._ok(data)

    @quart_app.post("/admin/agent-workspaces/<uuid:workspace_id>/stop")
    async def admin_agent_workspaces_stop(workspace_id):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceError,
            AdminAgentWorkspaceService,
        )

        try:
            data = await a._to_thread(
                a._get_service(AdminAgentWorkspaceService).stop_workspace,
                workspace_id=workspace_id,
                admin_user_id=_admin_uuid(admin),
            )
        except AdminAgentWorkspaceError as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(data)

    @quart_app.post("/admin/agent-workspaces/<uuid:workspace_id>/destroy")
    async def admin_agent_workspaces_destroy(workspace_id):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_host:manage")
        if err is not None:
            return err
        payload = await request.get_json(silent=True) or {}
        from internal.service.admin_agent_workspace_service import (
            AdminAgentWorkspaceError,
            AdminAgentWorkspaceService,
        )

        try:
            data = await a._to_thread(
                a._get_service(AdminAgentWorkspaceService).destroy_workspace,
                workspace_id=workspace_id,
                purge_volume=bool(payload.get("purge_volume", False)),
                admin_user_id=_admin_uuid(admin),
            )
        except AdminAgentWorkspaceError as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(data)


def _admin_uuid(admin) -> object:
    """退出登录的管理员在个别入口可能没有 id；审计字段允许 None。"""
    try:
        from uuid import UUID

        return UUID(str(admin.get("id"))) if admin.get("id") else None
    except Exception:
        return None
