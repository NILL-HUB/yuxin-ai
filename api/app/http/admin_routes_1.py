"""AdminApp 模块端点的 Quart 异步迁移（路由文件之一）。

实现来源：internal/handler/admin_app_handler.py
路径与 HTTP 方法来源：internal/router/router.py 中 ``self.admin_app_handler.`` 的注册段
"""
from uuid import UUID

from quart import request

from app.http.support import _int_arg

_registered = False


def _admin_run_owned_by(admin, status) -> bool:
    """管理端 run 属主校验。

    用户域 run 的 account_id 是账号 UUID（历史行为：管理员可排障任意 run）；
    管理端 Agent 对话 run 的 account_id 形如 ``admin:<admin_user_id>``，必须只允许
    发起该 run 的管理员读取状态/订阅帧/停止（与 `admin_agent` 会话的属主边界一致）。
    """
    account_id = str((status or {}).get("account_id") or "")
    if not account_id.startswith("admin:"):
        return True
    admin_id = str(getattr(admin, "id", "") or "")
    return account_id == f"admin:{admin_id}"


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/admin/apps")
    async def admin_app_list():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_app_schema import AdminAppPageResp
        from internal.service.admin_app_service import AdminAppService

        result = await a._to_thread(
            a._get_service(AdminAppService).list_apps,
            search=request.args.get("search") or "",
            status=request.args.get("status") or "all",
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        resp = AdminAppPageResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/apps/<uuid:app_id>")
    async def admin_app_get(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_app_schema import AdminAppResp
        from internal.service.admin_app_service import AdminAppService

        result = await a._to_thread(a._get_service(AdminAppService).get_app, app_id)
        resp = AdminAppResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/apps/<uuid:app_id>")
    async def admin_app_update(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_app_schema import AdminAppResp
        from internal.service.admin_app_service import AdminAppService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(
            a._get_service(AdminAppService).update_app,
            app_id,
            status=payload.get("status"),
            is_public=payload.get("is_public") if "is_public" in payload else None,
            agent_metadata=payload.get("agent_metadata") if "agent_metadata" in payload else None,
        )
        resp = AdminAppResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/apps/<uuid:app_id>/publish")
    async def admin_app_publish(app_id):
        """发布应用草稿配置为运行时配置（唯一合法发布入口）。

        默认不分享到广场；`share_to_square=true` 才同时公开。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_service import AppService

        payload = await request.get_json(force=True, silent=True) or {}
        app = await a._to_thread(
            a._get_service(AppService).publish_draft_app_config_for_admin,
            app_id,
            share_to_square=bool(payload.get("share_to_square", False)),
            admin_user_id=getattr(account, "id", None),
        )
        return a._ok(
            {
                "id": str(app.id),
                "status": str(app.status or ""),
                "is_public": bool(app.is_public),
                "app_config_id": str(getattr(app, "app_config_id", "") or ""),
            }
        )

    @quart_app.post("/admin/apps/<uuid:app_id>/evolve")
    async def admin_app_evolve(app_id):
        """免审批进化：更新平台 Agent 草稿并自动发布（质量门禁）。"""
        from app.http import asgi_app as a
        from internal.exception import FailException, ValidateErrorException
        from internal.service.app_service import AppService

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(
                a._get_service(AppService).evolve_platform_agent,
                app_id,
                patch=payload.get("patch") or {},
                quality_gate=bool(payload.get("quality_gate", True)),
                actor_agent_id=str(payload.get("actor_agent_id") or ""),
            )
        except (FailException, ValidateErrorException) as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(result)

    @quart_app.post("/admin/apps/<uuid:app_id>/offline")
    async def admin_app_offline(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.admin_app_service import AdminAppService

        await a._to_thread(a._get_service(AdminAppService).offline_app, app_id)
        return a._ok_msg("下架应用成功")

    @quart_app.put("/admin/apps/<uuid:app_id>/system-protection")
    async def admin_app_system_protection(app_id):
        """解除/恢复系统内置应用保护。

        唯一的绕行口，刻意设三重门槛：仅超级管理员 + 必须填原因 + 写审计日志。
        不提供界面按钮（前端只读展示「系统内置」标签），避免被顺手解除。
        """
        from app.http import asgi_app as a

        from internal.core.rbac import SUPER_ADMIN_ROLE_CODE

        admin, err = await a._resolve_admin_permission(None)
        if err is not None:
            return err
        roles = set((admin or {}).get("roles") or [])
        if SUPER_ADMIN_ROLE_CODE not in roles:
            return a._err("forbidden", "仅超级管理员可操作系统内置保护", 403)

        payload = await request.get_json(force=True, silent=True) or {}
        enabled = payload.get("enabled")
        reason = str(payload.get("reason") or "").strip()
        if not isinstance(enabled, bool) or not reason:
            return a._err(
                "invalid_request",
                "enabled 必须为布尔值，且必须填写原因（将写入审计日志）",
                400,
            )

        from internal.service.admin_app_service import AdminAppService

        result = await a._to_thread(
            a._get_service(AdminAppService).set_system_protection,
            app_id,
            enabled,
            admin_user_id=admin.get("id"),
            reason=reason,
        )
        return a._ok(result)

    @quart_app.post("/admin/apps/batch/offline")
    async def admin_app_batch_offline():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_app_schema import BatchOperationResp
        from internal.service.admin_app_service import AdminAppService

        payload = await request.get_json(force=True, silent=True) or {}
        app_ids = payload.get("app_ids") or []
        if not isinstance(app_ids, list) or len(app_ids) == 0:
            return a._json_resp(
                code="validate_error",
                message="应用ID列表不能为空",
                data={"app_ids": ["应用ID列表不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(AdminAppService).batch_offline_apps,
            [UUID(aid) for aid in app_ids],
        )
        resp = BatchOperationResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/apps/batch/delete")
    async def admin_app_batch_delete():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_app_schema import BatchOperationResp
        from internal.service.admin_app_service import AdminAppService

        payload = await request.get_json(force=True, silent=True) or {}
        app_ids = payload.get("app_ids") or []
        if not isinstance(app_ids, list) or len(app_ids) == 0:
            return a._json_resp(
                code="validate_error",
                message="应用ID列表不能为空",
                data={"app_ids": ["应用ID列表不能为空"]},
                status=400,
            )
        retention_days = payload.get("retention_days")
        result = await a._to_thread(
            a._get_service(AdminAppService).batch_delete_apps,
            [UUID(aid) for aid in app_ids],
            retention_days=retention_days,
            deleted_by=str(account.id),
        )
        resp = BatchOperationResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/apps")
    async def admin_app_create():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return a._json_resp(
                code="validate_error",
                message="应用名称不能为空",
                data={"name": ["应用名称不能为空"]},
                status=400,
            )
        req = a.SimpleNamespace(
            name=a._field(name),
            icon=a._field(str(payload.get("icon") or "")),
            description=a._field(str(payload.get("description") or "")),
        )
        app = await a._to_thread(
            a._get_service(AppService).create_app,
            req,
            None,
            created_by_admin=str(account.id),
        )
        return a._ok({"id": str(app.id)})

    @quart_app.delete("/admin/apps/<uuid:app_id>")
    async def admin_app_delete(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        payload = await request.get_json(force=True, silent=True) or {}
        retention_days = payload.get("retention_days")
        await a._to_thread(
            a._get_service(AppService).delete_app_for_admin,
            app_id,
            retention_days=retention_days,
            deleted_by=str(account.id),
        )
        return a._ok_msg("删除Agent智能体应用成功")

    @quart_app.get("/admin/apps/<uuid:app_id>/draft-app-config")
    async def admin_app_get_draft_app_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        draft_app_config = await a._to_thread(
            a._get_service(AppService).get_draft_app_config_for_admin, app_id
        )
        return a._ok(draft_app_config)

    @quart_app.post("/admin/apps/<uuid:app_id>/draft-app-config")
    async def admin_app_update_draft_app_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        draft_app_config = await request.get_json(force=True, silent=True) or {}
        await a._to_thread(
            a._get_service(AppService).update_draft_app_config_for_admin,
            app_id,
            draft_app_config,
        )
        return a._ok_msg("更新应用草稿配置成功")

    @quart_app.post("/admin/apps/<uuid:app_id>/regenerate-icon")
    async def admin_app_regenerate_icon(app_id):
        """重新生成应用图标（管理端入口）。

        为什么补这个端点：用户端 `POST /apps/<id>/regenerate-icon` 对用户 JWT 被
        `_USER_API_BLOCKED_WRITE_PREFIXES`（"/apps"）封禁、对管理员 JWT 被
        `_resolve_account`（"管理员账号不可访问用户端接口"）拒绝，管理端此前没有
        替代入口 ⇒ 图标重生成**完全不可达**（2026-10-12 实测）。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        icon = await a._to_thread(
            a._get_service(AppService).regenerate_icon_for_admin, app_id
        )
        return a._ok({"icon": icon})

    @quart_app.post("/admin/apps/generate-icon-preview")
    async def admin_app_generate_icon_preview():
        """生成应用图标预览（不落库）——admin 配置面专用（与 MCP 的预览端点同约定）。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return a._json_resp(
                code="validate_error",
                message="name不能为空",
                data={"name": ["name不能为空"]},
                status=400,
            )
        icon = await a._to_thread(
            a._get_service(AppService).generate_icon_preview_for_admin,
            name,
            str(payload.get("description") or ""),
        )
        return a._ok({"icon": icon})

    @quart_app.get("/admin/apps/<uuid:app_id>/published-config")
    async def admin_app_get_published_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        published_config = await a._to_thread(
            a._get_service(AppService).get_published_config_for_admin, app_id
        )
        return a._ok(published_config)

    @quart_app.post("/admin/apps/<uuid:app_id>/published-config/regenerate-web-app-token")
    async def admin_app_regenerate_web_app_token(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        token = await a._to_thread(
            a._get_service(AppService).regenerate_web_app_token_for_admin, app_id
        )
        return a._ok({"token": token})

    @quart_app.get("/admin/apps/<uuid:app_id>/wechat-config")
    async def admin_app_get_wechat_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.platform_schema import GetWechatConfigResp
        from internal.service import PlatformService

        wechat_config = await a._to_thread(
            a._get_service(PlatformService).get_wechat_config_for_admin, app_id
        )
        resp = GetWechatConfigResp()
        return a._ok(resp.dump(wechat_config))

    @quart_app.post("/admin/apps/<uuid:app_id>/wechat-config")
    async def admin_app_update_wechat_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import PlatformService

        payload = await request.get_json(force=True, silent=True) or {}
        req = a.SimpleNamespace(
            wechat_app_id=a._field(str(payload.get("wechat_app_id") or "")),
            wechat_app_secret=a._field(str(payload.get("wechat_app_secret") or "")),
            wechat_token=a._field(str(payload.get("wechat_token") or "")),
        )
        await a._to_thread(
            a._get_service(PlatformService).update_wechat_config_for_admin, app_id, req
        )
        return a._ok_msg("更新Agent应用微信公众号配置成功")

    @quart_app.post("/admin/apps/<uuid:app_id>/share-to-square")
    async def admin_app_share_app_to_square(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import PublicAppService

        payload = await request.get_json(force=True, silent=True) or {}
        tags = str(payload.get("tags") or "") or None
        await a._to_thread(
            a._get_service(PublicAppService).share_app_to_square_for_admin, app_id, tags
        )
        return a._ok_msg("应用已共享到广场")

    @quart_app.post("/admin/apps/<uuid:app_id>/unshare-from-square")
    async def admin_app_unshare_app_from_square(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import PublicAppService

        await a._to_thread(
            a._get_service(PublicAppService).unshare_app_from_square_for_admin, app_id
        )
        return a._ok_msg("应用已从广场取消共享")

    @quart_app.get("/admin/apps/tags")
    async def admin_app_get_app_tags():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.entity.tag_entity import APP_TAGS

        # 固定 13 类目录：此前把库内已有 App.tags 字符串聚合后回显成选项，
        # 形成「历史关键词 → 下拉选项 → 再次写入」的自引用循环，标签语义永远收敛不了。
        return a._ok({"tags": list(APP_TAGS)})

    @quart_app.post("/admin/apps/<uuid:app_id>/prompt-compare/chat")
    async def admin_app_prompt_compare_chat(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_debug_service import AppDebugService
        from pkg.response import Response as PkgResponse

        payload = await request.get_json(force=True, silent=True) or {}
        query = str(payload.get("query") or "").strip()
        preset_prompt = str(payload.get("preset_prompt") or "").strip()
        if not query:
            return a._json_resp(
                code="validate_error",
                message="用户提问query不能为空",
                data={"query": ["用户提问query不能为空"]},
                status=400,
            )
        if not preset_prompt:
            return a._json_resp(
                code="validate_error",
                message="提示词不能为空",
                data={"preset_prompt": ["提示词不能为空"]},
                status=400,
            )
        req = a.SimpleNamespace(
            lane_id=a._field(str(payload.get("lane_id") or "")),
            query=a._field(query),
            preset_prompt=a._field(preset_prompt),
            model_config=a._field(payload.get("model_config") or {}),
            history=a._field(payload.get("history") or []),
        )
        response = await a._to_thread(
            a._get_service(AppDebugService).prompt_compare_chat_for_admin, app_id, req
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        if isinstance(response, PkgResponse):
            return a._ok(response.data)
        return a._ok(response)

    @quart_app.post("/admin/apps/<uuid:app_id>/prompt-compare/tasks/<uuid:task_id>/stop")
    async def admin_app_stop_prompt_compare_chat(app_id, task_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_debug_service import AppDebugService

        await a._to_thread(
            a._get_service(AppDebugService).stop_prompt_compare_chat_for_admin,
            app_id,
            task_id,
        )
        return a._ok_msg("停止提示词对比调试会话成功")

    @quart_app.get("/admin/apps/<uuid:app_id>/summary")
    async def admin_app_get_debug_summary(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_debug_service import AppDebugService

        summary = await a._to_thread(
            a._get_service(AppDebugService).get_debug_conversation_summary_for_admin,
            app_id,
        )
        return a._ok({"summary": summary})

    @quart_app.post("/admin/apps/<uuid:app_id>/summary")
    async def admin_app_update_debug_summary(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_debug_service import AppDebugService

        payload = await request.get_json(force=True, silent=True) or {}
        summary = str(payload.get("summary") or "")
        await a._to_thread(
            a._get_service(AppDebugService).update_debug_conversation_summary_for_admin,
            app_id,
            summary,
        )
        return a._ok_msg("更新AI应用长期记忆成功")

    @quart_app.post("/admin/apps/<uuid:app_id>/conversations/delete-debug-conversation")
    async def admin_app_delete_debug_conversation(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_debug_service import AppDebugService

        await a._to_thread(
            a._get_service(AppDebugService).delete_debug_conversation_for_admin,
            app_id,
        )
        return a._ok_msg("清空应用调试会话记录成功")

    @quart_app.post("/admin/apps/<uuid:app_id>/conversations/tasks/<uuid:task_id>/stop")
    async def admin_app_stop_debug_chat(app_id, task_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_debug_service import AppDebugService

        await a._to_thread(
            a._get_service(AppDebugService).stop_debug_chat_for_admin,
            app_id,
            task_id,
        )
        return a._ok_msg("停止应用调试会话成功")

    @quart_app.get("/admin/apps/<uuid:app_id>/conversations/messages")
    async def admin_app_get_debug_conversation_messages(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from dataclasses import asdict as _asdict
        from internal.schema.app_schema import GetDebugConversationMessagesWithPageResp
        from internal.service.app_debug_service import AppDebugService

        req = a.SimpleNamespace(
            current_page=a._field(a._int_arg("current_page", 1), 1),
            page_size=a._field(a._int_arg("page_size", 20), 20),
            created_at=a._field(a._int_arg("created_at", 0), 0),
            conversation_id=a._field(request.args.get("conversation_id"), None),
        )
        messages, paginator = await a._to_thread(
            a._get_service(AppDebugService).get_debug_conversation_messages_with_page_for_admin,
            app_id,
            req,
        )
        resp = GetDebugConversationMessagesWithPageResp(many=True)
        return a._ok({"list": resp.dump(messages), "paginator": _asdict(paginator)})

    @quart_app.post("/admin/apps/<uuid:app_id>/conversations")
    async def admin_app_debug_chat(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.app_service import AppService
        from internal.service.chat_run_dispatch_service import ChatRunDispatchService
        from internal.service.chat_run_service import ChatRunService

        payload = await request.get_json(force=True, silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            return a._json_resp(
                code="validate_error",
                message="用户提问query不能为空",
                data={"query": ["用户提问query不能为空"]},
                status=400,
            )
        # 平台级 App（account_id=NULL，管理员创建/自进化产出）没有归属账号，
        # 而对话派发必须有一个执行账号。这里允许管理员显式指定 `debug_account_id`
        # 用某个真实用户账号跑调试；不指定时给出**可操作**的提示，而不是
        # 「资源所属账号不存在」（2026-11-30 实测：admin 造完 App 无法自测，
        # 只能等用户侧反馈，闭环断了）。
        debug_account_id = str(payload.get("debug_account_id") or "").strip()
        if debug_account_id:
            from internal.model.account import Account

            owner = await a._to_thread(
                lambda: a._get_service(AppService)
                .db.session.query(Account)
                .filter(Account.id == debug_account_id)
                .one_or_none()
            )
            if owner is None:
                return a._json_resp(
                    code="not_found",
                    message="指定的调试账号不存在",
                    data={"debug_account_id": ["账号不存在"]},
                    status=404,
                )
        else:
            owner = await a._to_thread(
                a._get_service(AppService).get_app_owner_account_for_admin, app_id
            )
        dispatcher = a._get_service(ChatRunDispatchService)
        run_service = a._get_service(ChatRunService)
        try:
            run_id = await a._to_thread(
                dispatcher.dispatch,
                account_id=owner.id,
                conversation_id=str(payload.get("conversation_id") or ""),
                query=query,
                entry_kind="admin_debug",
                entry_payload={
                    "app_id": str(app_id),
                    # 平台级 App 无归属账号：把执行账号透传到 Celery 侧
                    **({"debug_account_id": debug_account_id} if debug_account_id else {}),
                },
                image_urls=list(payload.get("image_urls") or []),
                # 附件全量透传（2026-12-10 修断链）：dispatch 与后续
                # prepare_attachment_context 支持四类附件，路由此前只传图片。
                audio_urls=list(payload.get("audio_urls") or []),
                video_urls=list(payload.get("video_urls") or []),
                file_urls=list(payload.get("file_urls") or []),
                reasoning_effort=str(payload.get("reasoning_effort") or ""),
                dispatch_source="admin_debug",
            )
        except Exception as exc:
            return a._json_resp(
                code="service_unavailable",
                message=f"任务队列不可用，请稍后重试：{exc}",
                data={},
                status=503,
            )
        return a._sse_response(run_service.iter_frames(run_id))

    # ------------------------------------------------------------------
    # 管理端 · run 订阅/停止（admin token 不能访问用户端 run 接口）
    # ------------------------------------------------------------------

    @quart_app.get("/admin/chat-runs/<uuid:run_id>")
    async def admin_chat_run_status(run_id):
        from app.http import asgi_app as a
        from internal.service.chat_run_service import ChatRunService

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        status = await a._to_thread(a._get_service(ChatRunService).get, str(run_id))
        if status is None:
            return a._json_resp(
                code="not_found", message="任务不存在或已过期", data={}, status=404
            )
        if not _admin_run_owned_by(_admin, status):
            return a._json_resp(
                code="forbidden", message="无权访问该管理端运行任务", data={}, status=403
            )
        return a._ok(status)

    @quart_app.get("/admin/chat-runs/<uuid:run_id>/stream")
    async def admin_chat_run_stream(run_id):
        from app.http import asgi_app as a
        from internal.service.chat_run_service import ChatRunService

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        run_service = a._get_service(ChatRunService)
        status = await a._to_thread(run_service.get, str(run_id))
        if status is None:
            return a._json_resp(
                code="not_found", message="任务不存在或已过期", data={}, status=404
            )
        if not _admin_run_owned_by(_admin, status):
            return a._json_resp(
                code="forbidden", message="无权访问该管理端运行任务", data={}, status=403
            )
        after = a._int_arg("after", 0)
        return a._sse_response(run_service.iter_frames(str(run_id), after=after))

    @quart_app.post("/admin/chat-runs/<uuid:run_id>/stop")
    async def admin_chat_run_stop(run_id):
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model import Account
        from internal.service.chat_run_service import ChatRunService

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        run_service = a._get_service(ChatRunService)
        status = await a._to_thread(run_service.get, str(run_id))
        if status is None:
            return a._json_resp(
                code="not_found", message="任务不存在或已过期", data={}, status=404
            )
        if not _admin_run_owned_by(_admin, status):
            return a._json_resp(
                code="forbidden", message="无权访问该管理端运行任务", data={}, status=403
            )
        await a._to_thread(run_service.request_cancel, str(run_id))
        message_id = str(status.get("message_id") or "").strip()
        account_id = str(status.get("account_id") or "").strip()
        # 管理端 Agent run 的 account_id 是 `admin:<id>`（无用户 Account/消息 id）；
        # 其取消由 worker 的 cancel_check 收口，不调用用户端 stop_chat。
        if message_id and account_id and not account_id.startswith("admin:"):
            from internal.service import AssistantAgentService

            def _stop():
                account = (
                    db.session.query(Account)
                    .filter(Account.id == UUID(account_id))
                    .one_or_none()
                )
                if account is not None:
                    AssistantAgentService.stop_chat(
                        UUID(message_id),
                        account,
                        a._get_service(AssistantAgentService),
                    )

            try:
                await a._to_thread(_stop)
            except Exception:
                import logging

                logging.getLogger(__name__).warning(
                    "admin run stop 调用 stop_chat 失败 run_id=%s",
                    run_id,
                    exc_info=True,
                )
        return a._ok({"run_id": str(run_id), "cancel_requested": True})

    # ------------------------------------------------------------------
    # 管理端应用调试 · 对话排队
    # （admin token 不允许访问用户端接口，这里走 /admin 前缀复用同一队列服务）
    # ------------------------------------------------------------------

    async def _admin_chat_queue_service(app_id, conversation_id):
        """校验「该应用的调试会话」归属，返回 `(队列服务, 会话)`。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException
        from internal.service import ConversationService
        from internal.service.app_service import AppService
        from internal.service.chat_queue_service import ChatQueueService

        def _load():
            owner = a._get_service(AppService).get_app_owner_account_for_admin(app_id)
            conversation = a._get_service(ConversationService).get_conversation(
                conversation_id, owner
            )
            if str(conversation.app_id or "") != str(app_id) or str(
                conversation.invoke_from or ""
            ) != "debugger":
                raise NotFoundException("该会话不是该应用的调试会话")
            return conversation

        conversation = await a._to_thread(_load)
        return a._get_service(ChatQueueService), conversation

    @quart_app.get(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue"
    )
    async def admin_app_chat_queue_list(app_id, conversation_id):
        from app.http import asgi_app as a
        from app.http.schedule_assistant_routes import _conversation_is_running

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        key = str(conversation_id)
        items = await a._to_thread(service.list_items, key)
        paused = await a._to_thread(service.is_paused, key)
        running = await _conversation_is_running(key)
        from internal.service.chat_run_service import ChatRunService

        active = await a._to_thread(
            a._get_service(ChatRunService).get_active_for_conversation, key
        )
        return a._ok(
            {
                "items": items,
                "paused": paused,
                "running": running,
                "active_run_id": str((active or {}).get("run_id") or ""),
                "active_message_id": str((active or {}).get("message_id") or ""),
                "active_frame_count": int((active or {}).get("frame_count") or 0),
            }
        )

    @quart_app.post(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue"
    )
    async def admin_app_chat_queue_enqueue(app_id, conversation_id):
        from app.http import asgi_app as a
        from internal.exception import ValidateErrorException
        from internal.service.chat_queue_service import ChatQueueFullError

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            raise ValidateErrorException("排队消息不能为空")
        # 与调试对话端点一致：平台级 App 需要显式执行账号
        debug_account_id = str(payload.get("debug_account_id") or "").strip()
        try:
            item = await a._to_thread(
                service.enqueue,
                str(conversation_id),
                str(_conversation.created_by or ""),
                query=query,
                image_urls=list(payload.get("image_urls") or []),
                device_id=_conversation.desktop_device_id,
                reasoning_effort=str(payload.get("reasoning_effort") or ""),
                entry_kind="admin_debug",
                entry_payload={
                    "app_id": str(app_id),
                    # 平台级 App 无归属账号：把执行账号透传到 Celery 侧
                    **({"debug_account_id": debug_account_id} if debug_account_id else {}),
                },
            )
        except ChatQueueFullError as exc:
            return a._json_resp(
                code="conflict", message=str(exc), data={}, status=409
            )
        return a._ok({"item": item})

    @quart_app.delete(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue/"
        "<string:item_id>"
    )
    async def admin_app_chat_queue_remove(app_id, conversation_id, item_id):
        from app.http import asgi_app as a

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        removed = await a._to_thread(
            service.remove, str(conversation_id), str(item_id)
        )
        return a._ok({"removed": removed})

    @quart_app.post(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue/pause"
    )
    async def admin_app_chat_queue_pause(app_id, conversation_id):
        from app.http import asgi_app as a

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        paused = bool(payload.get("paused", True))
        await a._to_thread(service.set_paused, str(conversation_id), paused)
        return a._ok({"paused": paused})

    @quart_app.post(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue/claim"
    )
    async def admin_app_chat_queue_claim(app_id, conversation_id):
        from app.http import asgi_app as a

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        claimed = await a._to_thread(service.claim_next, str(conversation_id))
        return a._ok(claimed or {"item": None, "claim_token": ""})

    @quart_app.post(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue/ack"
    )
    async def admin_app_chat_queue_ack(app_id, conversation_id):
        from app.http import asgi_app as a

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        removed = await a._to_thread(
            service.ack,
            str(conversation_id),
            str(payload.get("item_id") or ""),
            str(payload.get("claim_token") or ""),
        )
        return a._ok({"acknowledged": removed})

    @quart_app.post(
        "/admin/apps/<uuid:app_id>/conversations/<uuid:conversation_id>/queue/release"
    )
    async def admin_app_chat_queue_release(app_id, conversation_id):
        from app.http import asgi_app as a

        _admin, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        service, _conversation = await _admin_chat_queue_service(app_id, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        restored = await a._to_thread(
            service.release,
            str(conversation_id),
            str(payload.get("item_id") or ""),
            str(payload.get("claim_token") or ""),
        )
        return a._ok({"released": restored})

    @quart_app.get("/admin/apps/<uuid:app_id>/analysis")
    async def admin_app_get_app_analysis(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AnalysisService

        app_analysis = await a._to_thread(
            a._get_service(AnalysisService).get_app_analysis_for_admin, app_id
        )
        return a._ok(app_analysis)

    @quart_app.get("/admin/apps/<uuid:app_id>/versions")
    async def admin_app_get_versions(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.app_schema import GetPublishHistoriesWithPageResp
        from internal.service import AppService

        versions = await a._to_thread(
            a._get_service(AppService).get_versions_for_admin, app_id
        )
        resp = GetPublishHistoriesWithPageResp(many=True)
        return a._ok({"list": resp.dump(versions)})

    @quart_app.post("/admin/apps/import")
    async def admin_app_import_app():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        body = await request.get_json(force=True, silent=True)
        if not isinstance(body, dict):
            return a._json_resp(
                code="validate_error",
                message="请求体必须是 JSON 对象",
                data={"json_data": ["请求体必须是 JSON 对象"]},
                status=400,
            )
        if isinstance(body.get("json_data"), dict):
            json_data = body["json_data"]
            overwrite_name = bool(body.get("overwrite_name", False))
        elif body.get("format") == "yujianwo-app":
            json_data = body
            overwrite_name = request.args.get("overwrite_name", "").lower() in ("true", "1", "yes")
        else:
            return a._json_resp(
                code="validate_error",
                message="无法识别的导入数据格式，缺少 json_data 字段或 format 字段不正确",
                data={"json_data": ["无法识别的导入数据格式，缺少 json_data 字段或 format 字段不正确"]},
                status=400,
            )
        app = await a._to_thread(
            a._get_service(AppService).import_app_for_admin,
            json_data,
            overwrite_name=overwrite_name,
            created_by_admin=str(account.id),
        )
        return a._ok({"id": str(app.id)})

    @quart_app.get("/admin/apps/<uuid:app_id>/export")
    async def admin_app_export_app(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import AppService

        export_data = await a._to_thread(
            a._get_service(AppService).export_app_for_admin, app_id
        )
        return a._ok(export_data)

    # ===================== Agent 创建提案（指挥官提案 → 管理员审批） =====================
    # 产品决策：Agent 归平台、用户只使用；首建需管理员审批，审批后系统自动创建并发布。
    @quart_app.get("/admin/agent-proposals")
    async def admin_agent_proposal_list():
        from app.http import asgi_app as a
        from internal.service.agent_creation_proposal_service import (
            AgentCreationProposalService,
        )

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(AgentCreationProposalService).list_proposals,
            status=request.args.get("status", ""),
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        return a._ok(result)

    @quart_app.get("/admin/agent-evolution")
    async def admin_agent_evolution_overview():
        """自进化概览：任务签名 → 已沉淀 App、样本量、进化次数与质量指标。"""
        from app.http import asgi_app as a
        from internal.service.agent_evolution_service import AgentEvolutionService

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(AgentEvolutionService).evolution_overview,
            limit=_int_arg("limit", 100),
        )
        return a._ok(result)

    @quart_app.post("/admin/agent-evolution/run")
    async def admin_agent_evolution_run():
        """手动触发单账号的「重复任务 → App 提案/进化」扫描（每日巩固之外的补跑）。"""
        from app.http import asgi_app as a
        from internal.service.agent_evolution_service import AgentEvolutionService

        payload = await request.get_json(force=True, silent=True) or {}
        raw = str(payload.get("account_id") or "").strip()
        try:
            account_id = UUID(raw)
        except (TypeError, ValueError):
            return a._json_resp(
                code="validate_error", message="account_id 必须是合法 UUID", status=400
            )
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(AgentEvolutionService).run_for_account, account_id
        )
        return a._ok(result)

    @quart_app.post("/admin/agent-proposals")
    async def admin_agent_proposal_create():
        from app.http import asgi_app as a
        from internal.exception import ValidateErrorException
        from internal.service.agent_creation_proposal_service import (
            AgentCreationProposalService,
        )

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        try:
            proposal = await a._to_thread(
                a._get_service(AgentCreationProposalService).create_proposal,
                requirement=payload.get("requirement") or "",
                draft_config=payload.get("draft_config") or {},
                account_id=None,
                proposer_agent=payload.get("proposer_agent") or "conductor",
                capability_fingerprint=payload.get("capability_fingerprint") or {},
                similar_agents=payload.get("similar_agents") or [],
            )
        except ValidateErrorException as exc:
            return a._err("invalid_request", str(exc), 400)
        return a._ok({"id": str(proposal.id), "status": proposal.status})

    @quart_app.post("/admin/agent-proposals/<uuid:proposal_id>/approve")
    async def admin_agent_proposal_approve(proposal_id):
        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.agent_creation_proposal_service import (
            AgentCreationProposalService,
        )

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(
                a._get_service(AgentCreationProposalService).approve,
                proposal_id,
                admin_user_id=getattr(account, "id", None),
                comment=payload.get("comment") or "",
            )
        except NotFoundException:
            return a._err("proposal_not_found", "提案不存在", 404)
        except ValidateErrorException as exc:
            return a._err("invalid_state", str(exc), 400)
        except Exception as exc:
            return a._err("proposal_create_failed", str(exc), 500)
        return a._ok(result)

    @quart_app.post("/admin/agent-proposals/<uuid:proposal_id>/reject")
    async def admin_agent_proposal_reject(proposal_id):
        from app.http import asgi_app as a
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.agent_creation_proposal_service import (
            AgentCreationProposalService,
        )

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(
                a._get_service(AgentCreationProposalService).reject,
                proposal_id,
                admin_user_id=getattr(account, "id", None),
                comment=payload.get("comment") or "",
            )
        except NotFoundException:
            return a._err("proposal_not_found", "提案不存在", 404)
        except ValidateErrorException as exc:
            return a._err("invalid_state", str(exc), 400)
        return a._ok(result)
