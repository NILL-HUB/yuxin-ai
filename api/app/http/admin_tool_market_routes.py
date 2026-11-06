"""Admin 工具市场端点：外部目录浏览/同步、能力缺口、获取提案审批。

挂在 `admin_routes_6` 的治理板块之外独立成文件，避免继续膨胀；权限复用
`tool_governance:read/manage`（目录与提案都属于工具治理面）。

自动审批的边界：A/B 档由规则引擎在 `ToolAcquisitionService.create_proposal` 内
直接执行（带观察期），本文件只暴露**人工**动作（approve/reject/rollback）与只读查询。
"""

from quart import request

_registered = False


def _int_arg(name, default):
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

    # ===================== 外部工具目录 =====================

    @quart_app.get("/admin/tool-catalog")
    async def admin_tool_catalog_list():
        from app.http import asgi_app as a
        from internal.service.tool_catalog_service import ToolCatalogService

        result = await a._to_thread(
            a._get_service(ToolCatalogService).list_catalog,
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
            keyword=request.args.get("keyword") or "",
            source=request.args.get("source") or "",
            status=request.args.get("status") or "",
            transport_kind=request.args.get("transport_kind") or "",
        )
        return a._ok(result)

    @quart_app.get("/admin/tool-catalog/stats")
    async def admin_tool_catalog_stats():
        from app.http import asgi_app as a
        from internal.service.tool_catalog_service import ToolCatalogService

        result = await a._to_thread(a._get_service(ToolCatalogService).get_catalog_stats)
        return a._ok(result)

    @quart_app.post("/admin/tool-catalog/sync")
    async def admin_tool_catalog_sync():
        from app.http import asgi_app as a
        from internal.service.tool_catalog_service import ToolCatalogService

        payload = await request.get_json(force=True, silent=True) or {}
        raw_sources = payload.get("sources")
        sources = (
            [str(item).strip() for item in raw_sources if str(item).strip()]
            if isinstance(raw_sources, list)
            else None
        )
        max_pages = int(payload.get("max_pages") or 0) or None
        result = await a._to_thread(
            a._get_service(ToolCatalogService).sync_all_sources,
            sources=sources,
            max_pages=max_pages,
        )
        return a._ok(result)

    @quart_app.post("/admin/tool-catalog/<uuid:catalog_id>/status")
    async def admin_tool_catalog_status(catalog_id):
        from app.http import asgi_app as a
        from internal.service.tool_catalog_service import ToolCatalogService

        payload = await request.get_json(force=True, silent=True) or {}
        status = str(payload.get("status") or "").strip()
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                a._get_service(ToolCatalogService).set_status,
                catalog_id,
                status,
                admin_user_id=getattr(account, "id", None),
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    # ===================== 能力缺口 =====================

    @quart_app.get("/admin/capability-gaps")
    async def admin_capability_gaps():
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        result = await a._to_thread(
            a._get_service(ToolAcquisitionService).list_gap_clusters,
            days=_int_arg("days", 14),
            min_count=_int_arg("min_count", 1),
            limit=_int_arg("limit", 50),
        )
        return a._ok({"list": result})

    # ===================== 获取提案 =====================

    @quart_app.get("/admin/tool-proposals")
    async def admin_tool_proposals_list():
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        result = await a._to_thread(
            a._get_service(ToolAcquisitionService).list_proposals,
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
            status=request.args.get("status") or "",
            tier=request.args.get("tier") or "",
            keyword=request.args.get("keyword") or "",
        )
        return a._ok(result)

    @quart_app.get("/admin/tool-proposals/stats")
    async def admin_tool_proposals_stats():
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        result = await a._to_thread(a._get_service(ToolAcquisitionService).get_stats)
        return a._ok(result)

    @quart_app.get("/admin/tool-proposals/<uuid:proposal_id>")
    async def admin_tool_proposal_get(proposal_id):
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        try:
            result = await a._to_thread(
                a._get_service(ToolAcquisitionService).get_proposal, proposal_id
            )
        except ValueError as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        return a._ok(result)

    @quart_app.post("/admin/tool-proposals")
    async def admin_tool_proposal_create():
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        payload = await request.get_json(force=True, silent=True) or {}
        gap_descriptor = str(payload.get("gap_descriptor") or payload.get("gap_key") or "").strip()
        if not gap_descriptor:
            return a._json_resp(
                code="validate_error", message="gap_descriptor不能为空", status=400
            )
        try:
            result = await a._to_thread(
                a._get_service(ToolAcquisitionService).create_proposal,
                gap_key=gap_descriptor,
                gap_descriptor=gap_descriptor,
                evidence={"source": "manual_admin"},
                auto_decide=bool(payload.get("auto_decide", True)),
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/admin/tool-proposals/<uuid:proposal_id>/approve")
    async def admin_tool_proposal_approve(proposal_id):
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                a._get_service(ToolAcquisitionService).approve,
                proposal_id,
                admin_user_id=getattr(account, "id", None),
                reviewer_agent="admin",
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/admin/tool-proposals/<uuid:proposal_id>/reject")
    async def admin_tool_proposal_reject(proposal_id):
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        payload = await request.get_json(force=True, silent=True) or {}
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(ToolAcquisitionService).reject,
            proposal_id,
            admin_user_id=getattr(account, "id", None),
            reason=str(payload.get("reason") or ""),
        )
        return a._ok(result)

    @quart_app.post("/admin/tool-proposals/<uuid:proposal_id>/rollback")
    async def admin_tool_proposal_rollback(proposal_id):
        from app.http import asgi_app as a
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        payload = await request.get_json(force=True, silent=True) or {}
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(ToolAcquisitionService).rollback,
            proposal_id,
            reason=str(payload.get("reason") or "manual"),
            admin_user_id=getattr(account, "id", None),
        )
        return a._ok(result)

    # ===================== 生命周期淘汰 =====================

    @quart_app.get("/admin/tool-lifecycle/records")
    async def admin_tool_lifecycle_records():
        from app.http import asgi_app as a
        from internal.service.tool_lifecycle_service import ToolLifecycleService

        result = await a._to_thread(
            a._get_service(ToolLifecycleService).list_records,
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
            action=request.args.get("action") or "",
            tool_id=request.args.get("tool_id") or "",
        )
        return a._ok(result)

    @quart_app.post("/admin/tool-lifecycle/sweep")
    async def admin_tool_lifecycle_sweep():
        """手动触发一轮淘汰扫描；`dry_run` 为空时取 admin 配置的 sweep_dry_run。"""
        from app.http import asgi_app as a
        from internal.service.tool_lifecycle_service import ToolLifecycleService

        payload = await request.get_json(force=True, silent=True) or {}
        raw_dry_run = payload.get("dry_run")
        dry_run = bool(raw_dry_run) if isinstance(raw_dry_run, bool) else None
        result = await a._to_thread(
            a._get_service(ToolLifecycleService).sweep,
            dry_run=dry_run,
        )
        return a._ok(result)

    @quart_app.get("/admin/tool-lifecycle/config")
    async def admin_tool_lifecycle_config():
        """只读展示当前阈值与目录源开关；写入统一走 /admin/global-control-config。"""
        from app.http import asgi_app as a
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        def _read():
            return {
                "tool_lifecycle": GlobalControlConfigService.get_tool_lifecycle(),
                "tool_catalog": GlobalControlConfigService.get_tool_catalog(),
            }

        result = await a._to_thread(_read)
        return a._ok(result)
