"""管理员 Agent 工作台 BFF 路由。

只做三件事：解析管理员身份、调用 `AdminWorkspaceService`、统一错误码。
所有业务聚合与审批分派在服务层，路由不重新实现权限或状态机。
"""
from __future__ import annotations

from quart import request

from internal.exception import NotFoundException


def register_routes(quart_app):
    @quart_app.get("/admin/workspace/overview")
    async def admin_workspace_overview():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("admin_workspace:read")
        if err is not None:
            return err

        from internal.service.admin_workspace_service import AdminWorkspaceService

        admin_user_id = _admin_uuid(admin)
        data = await a._to_thread(
            a._get_service(AdminWorkspaceService).overview,
            admin_user_id=admin_user_id,
            admin_permissions=list(admin.get("permissions") or []),
        )
        return a._ok(data)

    @quart_app.get("/admin/workspace/inbox")
    async def admin_workspace_inbox():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("admin_workspace:read")
        if err is not None:
            return err

        from internal.service.admin_workspace_service import AdminWorkspaceService

        item_type = str(request.args.get("type") or "").strip()
        status = str(request.args.get("status") or "pending").strip()
        try:
            limit = int(request.args.get("limit") or 100)
            offset = int(request.args.get("offset") or 0)
        except ValueError:
            return a._json_resp(code="validate_error", message="limit/offset 必须为整数", status=400)
        admin_user_id = _admin_uuid(admin)
        items = await a._to_thread(
            a._get_service(AdminWorkspaceService).inbox,
            admin_user_id=admin_user_id,
            admin_permissions=list(admin.get("permissions") or []),
            item_type=item_type,
            status=status,
            limit=limit,
            offset=offset,
        )
        return a._ok({"items": items})

    @quart_app.get("/admin/workspace/inbox/counts")
    async def admin_workspace_inbox_counts():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("admin_workspace:read")
        if err is not None:
            return err

        from internal.service.admin_workspace_service import AdminWorkspaceService

        counts = await a._to_thread(
            a._get_service(AdminWorkspaceService).counts,
            admin_user_id=_admin_uuid(admin),
            admin_permissions=list(admin.get("permissions") or []),
        )
        return a._ok({"counts": counts, "total": sum(counts.values())})

    @quart_app.post("/admin/workspace/inbox/resolve")
    async def admin_workspace_resolve():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("admin_workspace:read")
        if err is not None:
            return err

        from internal.service.admin_workspace_service import AdminWorkspaceService

        body = await request.get_json(force=True, silent=True) or {}
        item_type = str(body.get("type") or "").strip()
        item_id = str(body.get("id") or "").strip()
        action = str(body.get("action") or "").strip()
        reason = str(body.get("reason") or "").strip()
        if not item_type or not item_id or not action:
            return a._json_resp(
                code="validate_error",
                message="type/id/action 不能为空",
                status=400,
            )

        try:
            result = await a._to_thread(
                a._get_service(AdminWorkspaceService).resolve,
                admin_user_id=_admin_uuid(admin),
                admin_permissions=list(admin.get("permissions") or []),
                item_type=item_type,
                item_id=item_id,
                action=action,
                reason=reason,
            )
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.get("/admin/workspace/runs")
    async def admin_workspace_runs():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("admin_workspace:read")
        if err is not None:
            return err

        from internal.service.admin_workspace_service import AdminWorkspaceService
        from uuid import UUID

        agent_id = str(request.args.get("agent_id") or "").strip()
        trigger = str(request.args.get("trigger") or "").strip()
        status = str(request.args.get("status") or "").strip()
        try:
            limit = int(request.args.get("limit") or 50)
            offset = int(request.args.get("offset") or 0)
            agent_uuid = UUID(agent_id) if agent_id else None
        except ValueError:
            return a._json_resp(
                code="validate_error", message="agent_id/limit/offset 格式错误", status=400
            )
        items = await a._to_thread(
            a._get_service(AdminWorkspaceService).runs,
            admin_user_id=_admin_uuid(admin),
            agent_id=agent_uuid,
            trigger=trigger,
            status=status,
            limit=limit,
            offset=offset,
        )
        return a._ok({"items": items})

    @quart_app.get("/admin/workspace/runs/<uuid:run_id>")
    async def admin_workspace_run_detail(run_id):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("admin_workspace:read")
        if err is not None:
            return err

        from internal.service.admin_agent_run_service import AdminAgentRunService

        run = await a._to_thread(
            a._get_service(AdminAgentRunService).get,
            run_id,
            admin_user_id=_admin_uuid(admin),
        )
        if run is None:
            return a._json_resp(code="not_found", message="运行记录不存在", status=404)
        return a._ok(
            {
                "id": str(run.id),
                "agent_id": str(run.agent_id or ""),
                "trigger": str(run.trigger or ""),
                "status": str(run.status or ""),
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                "duration_ms": int(run.duration_ms or 0),
                "tokens": int(run.tokens or 0),
                "conversation_id": str(run.conversation_id or ""),
                "schedule_run_id": str(run.schedule_run_id or ""),
                "error_code": str(run.error_code or ""),
                "error_message": str(run.error_message or ""),
                "summary": dict(run.summary or {}),
            }
        )


def _admin_uuid(admin):
    from uuid import UUID

    return UUID(str(admin.get("id")))
