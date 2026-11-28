"""杂项路由模块（从 asgi_app.py 拆分）：home/analysis/tool-inventory/language-models/notifications/tags/health/storage/metrics。"""
import logging
from dataclasses import asdict
from types import SimpleNamespace

from quart import Response, request

from app.http import support as _support
from app.http.support import (
    _err,
    _field,
    _int_arg,
    _json_resp,
    _ok,
    _ok_msg,
    _resolve_account,
    _to_thread,
)
from internal.service.language_model_service import LanguageModelService

_registered = False


def _get_service(cls):
    return _support._get_service(cls)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/home/intent")
    async def async_get_intent() -> Response:
        """async 获取用户意图识别结果。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.home_schema import GetIntentResp
        from internal.service.home_service import HomeService

        intent_result = await _to_thread(
            _get_service(HomeService).get_user_intent, account
        )
        return _ok(GetIntentResp().dump(intent_result))

    @quart_app.get("/analysis/<uuid:app_id>")
    async def async_get_app_analysis(app_id) -> Response:
        """async 获取应用统计分析。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.analysis_service import AnalysisService

        app_analysis = await _to_thread(
            _get_service(AnalysisService).get_app_analysis, app_id, account
        )
        return _ok(app_analysis)

    @quart_app.get("/language-models")
    async def async_get_language_models() -> Response:
        """async 获取全部语言模型提供商。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        return _ok(
            await _to_thread(_get_service(LanguageModelService).get_language_models)
        )

    @quart_app.get("/language-models/<string:provider_name>/icon")
    async def async_get_language_model_icon(provider_name) -> Response:
        """async 获取语言模型提供商图标。"""
        icon, mimetype = await _to_thread(
            _get_service(LanguageModelService).get_language_model_icon, provider_name
        )
        return Response(icon, mimetype=mimetype or "image/png")

    @quart_app.get("/language-models/<string:provider_name>/<string:model_name>")
    async def async_get_language_model(provider_name, model_name) -> Response:
        """async 获取语言模型详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        return _ok(
            await _to_thread(
                _get_service(LanguageModelService).get_language_model,
                provider_name,
                model_name,
            )
        )

    @quart_app.get("/notifications")
    async def async_get_notifications() -> Response:
        """async 获取用户通知列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.entity.agent_notification_entity import AgentNotificationEntity
        from internal.entity.document_index_notification_entity import (
            DocumentIndexNotificationEntity,
        )
        from internal.schema.agent_notification_schema import AgentNotificationSchema
        from internal.schema.document_index_notification_schema import (
            DocumentIndexNotificationSchema,
        )
        from internal.service.notification_service import NotificationService

        page = _int_arg("page", 1)
        limit = _int_arg("limit", 10)
        notification_type = request.args.get("type") or None
        if notification_type not in (None, "document", "agent"):
            return _json_resp(
                code="validate_error", message="通知类型非法", data={"type": ["通知类型非法"]}, status=400
            )

        notifications, total = await _to_thread(
            _get_service(NotificationService).get_user_notifications,
            account.id,
            limit=limit,
            offset=(page - 1) * limit,
            notification_type=notification_type,
        )
        serialized = []
        for notification in notifications:
            if isinstance(notification, AgentNotificationEntity):
                serialized.append(AgentNotificationSchema().dump(notification))
            elif isinstance(notification, DocumentIndexNotificationEntity):
                serialized.append(DocumentIndexNotificationSchema().dump(notification))
        return _ok(
            {
                "list": serialized,
                "paginator": {
                    "page": page,
                    "limit": limit,
                    "total": total,
                    "total_page": (total + limit - 1) // limit if total else 0,
                },
            }
        )

    @quart_app.post("/notifications/<string:notification_id>/read")
    async def async_mark_notification_as_read(notification_id) -> Response:
        """async 标记通知为已读。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.notification_service import NotificationService

        success = await _to_thread(
            _get_service(NotificationService).mark_as_read,
            account.id,
            notification_id,
        )
        if not success:
            return _json_resp(
                code="validate_error",
                message="通知不存在或无权限",
                data={"notification_id": ["通知不存在或无权限"]},
                status=400,
            )
        return _ok_msg("标记成功")

    @quart_app.delete("/notifications/<string:notification_id>")
    async def async_delete_notification(notification_id) -> Response:
        """async 删除通知。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.notification_service import NotificationService

        success = await _to_thread(
            _get_service(NotificationService).delete_notification,
            account.id,
            notification_id,
        )
        if not success:
            return _json_resp(
                code="validate_error",
                message="通知不存在或无权限",
                data={"notification_id": ["通知不存在或无权限"]},
                status=400,
            )
        return _ok_msg("删除成功")

    @quart_app.post("/tags")
    async def async_create_tag() -> Response:
        """async 创建标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import TagService

        payload = await request.get_json(force=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error", message="标签名称不能为空", data={"name": ["标签名称不能为空"]}, status=400
            )
        tag = await _to_thread(
            _get_service(TagService).create_tag,
            account_id=account.id,
            name=name,
            description=str(payload.get("description") or ""),
            tag_type=str(payload.get("tag_type") or "custom"),
        )
        return _ok({"id": tag.id})

    @quart_app.post("/tags/<uuid:tag_id>")
    async def async_update_tag(tag_id) -> Response:
        """async 更新标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import TagService

        payload = await request.get_json(force=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error", message="标签名称不能为空", data={"name": ["标签名称不能为空"]}, status=400
            )
        tag = await _to_thread(
            _get_service(TagService).update_tag,
            tag_id=tag_id,
            account_id=account.id,
            name=name,
            description=str(payload.get("description") or ""),
        )
        if not tag:
            return _json_resp(code="not_found", message="标签不存在", data=None, status=404)
        return _ok_msg("更新标签成功")

    @quart_app.post("/tags/<uuid:tag_id>/delete")
    async def async_delete_tag(tag_id) -> Response:
        """async 删除标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import TagService

        tag = await _to_thread(
            _get_service(TagService).delete_tag, tag_id, account.id
        )
        if not tag:
            return _json_resp(code="not_found", message="标签不存在", data=None, status=404)
        return _ok_msg("删除标签成功")

    @quart_app.get("/tags/<uuid:tag_id>")
    async def async_get_tag(tag_id) -> Response:
        """async 获取标签详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.tag_schema import TagResp
        from internal.service import TagService

        tag = await _to_thread(
            _get_service(TagService).get_tag_by_id, tag_id, account.id
        )
        if not tag:
            return _json_resp(code="not_found", message="标签不存在", data=None, status=404)
        return _ok(TagResp().dump(tag))

    @quart_app.get("/tags")
    async def async_list_tags() -> Response:
        """async 获取标签列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.tag_schema import TagResp
        from internal.service import TagService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            tag_type=_field(request.args.get("tag_type"), None),
            search_word=_field(request.args.get("search_word"), None),
        )
        tags, paginator = await _to_thread(
            _get_service(TagService).get_tags_with_page,
            req=req,
            account_id=account.id,
        )
        resp = TagResp(many=True)
        return _ok({"list": resp.dump(tags), "paginator": asdict(paginator)})

    @quart_app.get("/tags/dimensions")
    async def async_get_tag_dimensions() -> Response:
        """async 获取标签维度。"""
        from internal.schema.tag_schema import GetTagDimensionsResp
        from internal.service import TagService

        return _ok(
            GetTagDimensionsResp().dump(
                {"dimensions": await _to_thread(_get_service(TagService).get_tag_dimensions)}
            )
        )

    @quart_app.get("/tags/hot")
    async def async_get_hot_tags() -> Response:
        """async 获取热门标签。"""
        from internal.schema.tag_schema import GetHotTagsResp
        from internal.service import TagService

        return _ok(
            GetHotTagsResp().dump(
                {"hot_tags": await _to_thread(_get_service(TagService).get_hot_tags)}
            )
        )

    @quart_app.get("/site/filing")
    async def async_site_filing() -> Response:
        """公开站点备案信息（用户端页脚展示；管理员在全局控制配置维护）。

        无需认证：只返回 ICP 备案 / 公网安备的标签、编号与链接，不含任何账号数据；
        配置不可读时返回空对象，由前端回退到内置默认文案。
        """
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        try:
            data = await _to_thread(
                _get_service(GlobalControlConfigService).get_config, "site_filing"
            )
        except Exception:  # noqa: BLE001 - 备案信息失败不应影响首页可用
            data = {}
        return _ok(data)

    @quart_app.get("/health")
    async def async_health() -> Response:
        """async 健康检查接口（无需认证，探测数据库/缓存等依赖）。"""
        from internal.service.health_service import HealthService

        data = await _to_thread(_get_service(HealthService).check)
        return _ok(data)

    @quart_app.get("/healthz")
    async def async_healthz() -> Response:
        """async 轻量存活检查（不探测外部依赖）。"""
        return _ok({"status": "ok", "service": "llmops-api"})

    @quart_app.get("/ping")
    async def async_ping() -> Response:
        """async 心跳检查。"""
        return _ok({"pong": "success"})

    @quart_app.get("/storage/local/<path:key>")
    async def async_serve_local_storage_file(key) -> Response:
        """async 提供本地存储文件的 HTTP 访问（始终启用，支持运行时切换 local 后端）。

        **必须携带有效签名**：``exp``（unix 秒）+ ``sig``（HMAC-SHA256）。
        签名由 ``LocalStorageService.get_file_url`` 在服务端生成，因此
        ``<img>/<video>`` 的 src 可直接使用；裸 URL / 过期 / 篡改一律 403。
        """
        import os.path as _osp

        from quart import send_file
        from internal.service.storage.local_storage_service import (
            _get_local_storage_root,
            verify_local_storage_url,
        )

        storage_root = _osp.abspath(await _to_thread(_get_local_storage_root))
        safe_key = _osp.normpath(key).lstrip("/\\")
        if ".." in safe_key.split(_osp.sep):
            return Response("非法路径", status=400)

        ok, reason = verify_local_storage_url(
            safe_key,
            exp=request.args.get("exp"),
            sig=request.args.get("sig"),
        )
        if not ok:
            return _json_resp(code="forbidden", message=reason or "无权访问该文件", status=403)

        file_path = _osp.join(storage_root, safe_key)
        if not _osp.isfile(file_path):
            return Response("文件不存在", status=404)
        download_name = request.args.get("download") or None
        if download_name and "/" in download_name.replace("\\", "/"):
            download_name = _osp.basename(download_name)
        return await send_file(
            file_path,
            as_attachment=download_name is not None,
            attachment_filename=download_name,
        )

    # =========================================================
    # 主动动态（N1）：统一收件箱 + 信任账本
    # =========================================================

    def _serialize_feed_item(item) -> dict:
        return {
            "id": str(item.id),
            "kind": item.kind,
            "title": item.title,
            "summary": item.summary,
            "reason": item.reason,
            "payload": item.payload or {},
            "source_type": item.source_type,
            "source_id": item.source_id,
            "priority": item.priority,
            "status": item.status,
            "feedback": item.feedback,
            "requires_action": bool(getattr(item, "requires_action", False)),
            "attention_rank": int(getattr(item, "attention_rank", 0) or 0),
            "created_at": item.created_at.isoformat() if item.created_at else None,
        }

    @quart_app.get("/proactive-feed/settings")
    async def async_get_proactive_settings() -> Response:
        """主动性档位（N2）：results_only / opportunities / autonomous。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_decision_service import (
            PROACTIVITY_LEVELS,
            ProactiveDecisionService,
        )

        level = await _to_thread(
            _get_service(ProactiveDecisionService).get_level, account.id
        )
        quiet = await _to_thread(
            _get_service(ProactiveDecisionService).get_quiet_hours, account.id
        )
        from internal.service.proactive_personalization_service import (
            ProactivePersonalizationService,
        )

        personalization = _get_service(ProactivePersonalizationService)
        auto_adjust = await _to_thread(personalization.get_auto_adjust, account.id)
        timezone = await _to_thread(
            _get_service(ProactiveDecisionService).get_timezone, account.id
        )
        active_profile = await _to_thread(
            personalization.explain_active_hours, account.id
        )
        return _ok(
            {
                "level": level,
                "levels": list(PROACTIVITY_LEVELS),
                "quiet_hours": {"start": quiet[0], "end": quiet[1]},
                "auto_adjust": auto_adjust,
                "timezone": timezone,
                "active_profile": active_profile,
            }
        )

    @quart_app.put("/proactive-feed/settings")
    async def async_update_proactive_settings() -> Response:
        """更新主动性档位与静默时段（均可选，未传则保持原值）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_decision_service import ProactiveDecisionService

        service = _get_service(ProactiveDecisionService)
        payload = await request.get_json(force=True, silent=True) or {}
        level = str(payload.get("level") or "").strip()
        quiet = payload.get("quiet_hours") or {}

        if level:
            level = await _to_thread(service.set_level, account.id, level)
        else:
            level = await _to_thread(service.get_level, account.id)

        if quiet:
            start, end = await _to_thread(
                service.set_quiet_hours,
                account.id,
                int(quiet.get("start", 22)),
                int(quiet.get("end", 8)),
            )
        else:
            start, end = await _to_thread(service.get_quiet_hours, account.id)

        from internal.service.proactive_personalization_service import (
            ProactivePersonalizationService,
        )

        personalization = _get_service(ProactivePersonalizationService)
        if "auto_adjust" in payload:
            auto_adjust = await _to_thread(
                personalization.set_auto_adjust, account.id, bool(payload.get("auto_adjust"))
            )
        else:
            auto_adjust = await _to_thread(personalization.get_auto_adjust, account.id)

        if payload.get("timezone"):
            timezone = await _to_thread(
                service.set_timezone, account.id, str(payload["timezone"])
            )
        else:
            timezone = await _to_thread(service.get_timezone, account.id)

        return _ok(
            {
                "level": level,
                "quiet_hours": {"start": start, "end": end},
                "auto_adjust": auto_adjust,
                "timezone": timezone,
            }
        )

    # =========================================================
    # 长期目标（P1-7 用户可见入口）
    # =========================================================

    def _serialize_goal(goal) -> dict:
        return {
            "id": str(goal.id),
            "title": goal.title,
            "description": goal.description or "",
            "status": goal.status,
            "target_date": goal.target_date.isoformat() if goal.target_date else None,
            "last_progress_at": (
                goal.last_progress_at.isoformat() if goal.last_progress_at else None
            ),
            "created_at": goal.created_at.isoformat() if goal.created_at else None,
        }

    @quart_app.get("/goals")
    async def async_list_goals() -> Response:
        """当前用户的长期目标列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.user_goal_service import UserGoalService

        status = request.args.get("status") or None
        try:
            limit = int(request.args.get("limit") or 20)
        except (TypeError, ValueError):
            limit = 20
        goals = await _to_thread(
            _get_service(UserGoalService).list_goals, account.id, status, limit
        )
        return _ok({"list": [_serialize_goal(goal) for goal in goals]})

    @quart_app.get("/goals/<uuid:goal_id>")
    async def async_goal_detail(goal_id) -> Response:
        """目标详情：基础信息 + 进展时间线。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.user_goal_service import UserGoalService

        detail = await _to_thread(
            _get_service(UserGoalService).get_detail, account.id, goal_id
        )
        return _ok(
            {
                **_serialize_goal(detail["goal"]),
                "progress": detail["progress"],
            }
        )

    @quart_app.post("/goals/<uuid:goal_id>/progress")
    async def async_goal_add_progress(goal_id) -> Response:
        """记录一条目标进展。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.user_goal_service import UserGoalService

        payload = await request.get_json(force=True, silent=True) or {}
        note = str(payload.get("note") or "").strip()
        goal = await _to_thread(
            _get_service(UserGoalService).update_progress, account.id, goal_id, note
        )
        return _ok(_serialize_goal(goal))

    @quart_app.get("/proactive-feed/trust-stats")
    async def async_proactive_trust_stats() -> Response:
        """信任账本可视化：近 N 天有用/没用计数。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        days = _int_arg("days", 30)
        stats = await _to_thread(
            _get_service(ProactiveFeedService).trust_stats, account.id, days
        )
        return _ok(stats)

    @quart_app.get("/proactive-feed/stats")
    async def async_proactive_stats() -> Response:
        """用户视图：近 N 天小钰共判断多少次、展示多少、静默多少。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        days = _int_arg("days", 7)
        stats = await _to_thread(
            _get_service(ProactiveFeedService).stats, account.id, days
        )
        return _ok(stats)

    @quart_app.get("/proactive-feed/unread-count")
    async def async_proactive_feed_unread_count() -> Response:
        """未读动态数（侧栏角标；只算用户可见的 unread）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        count = await _to_thread(
            _get_service(ProactiveFeedService).unread_count, account.id
        )
        return _ok({"count": count})

    @quart_app.get("/proactive-feed/attention-count")
    async def async_proactive_feed_attention_count() -> Response:
        """待人处理数量（只算 confirm/execute/requires_action）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        count = await _to_thread(
            _get_service(ProactiveFeedService).attention_count, account.id
        )
        return _ok({"count": count})

    @quart_app.get("/proactive-feed")
    async def async_list_proactive_feed() -> Response:
        """获取小钰动态（默认全部状态，按时间倒序）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        page = _int_arg("page", 1)
        page_size = _int_arg("page_size", 20)
        status = request.args.get("status") or None
        scope = request.args.get("scope") or None
        kind = request.args.get("kind") or None
        items, total = await _to_thread(
            _get_service(ProactiveFeedService).list_items,
            account.id,
            page,
            page_size,
            status,
            scope,
            kind,
        )
        return _ok(
            {
                "list": [_serialize_feed_item(item) for item in items],
                "total": total,
                "page": page,
                "page_size": page_size,
            }
        )

    @quart_app.post("/proactive-feed/<uuid:item_id>/read")
    async def async_mark_proactive_feed_read(item_id) -> Response:
        """标记单条动态为已读。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        item = await _to_thread(
            _get_service(ProactiveFeedService).mark_read, account.id, item_id
        )
        return _ok(_serialize_feed_item(item))

    @quart_app.post("/proactive-feed/<uuid:item_id>/dismiss")
    async def async_dismiss_proactive_feed(item_id) -> Response:
        """真正处理掉一条动态（知道了/不再提醒）：落 dismissed，刷新后不再出现。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        item = await _to_thread(
            _get_service(ProactiveFeedService).dismiss, account.id, item_id
        )
        return _ok(_serialize_feed_item(item))

    @quart_app.post("/proactive-feed/read-all")
    async def async_proactive_feed_read_all() -> Response:
        """把未读动态全部标为已读（可按类型）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        payload = await request.get_json(force=True, silent=True) or {}
        kind = str(payload.get("kind") or "").strip() or None
        count = await _to_thread(
            _get_service(ProactiveFeedService).mark_all_read, account.id, kind
        )
        return _ok({"updated": count})

    @quart_app.post("/proactive-feed/<uuid:item_id>/feedback")
    async def async_proactive_feed_feedback(item_id) -> Response:
        """信任账本：useful / not_useful / mute_kind。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        payload = await request.get_json(force=True, silent=True) or {}
        action = str(payload.get("action") or "").strip()
        item = await _to_thread(
            _get_service(ProactiveFeedService).feedback, account.id, item_id, action
        )
        return _ok(_serialize_feed_item(item))

    # ---- 行动授权与单槽撤销（B-7）----

    @quart_app.get("/account/action-grants")
    async def async_get_action_grants() -> Response:
        """用户可见的后果授权（读/本机写/对外发送/花钱/删除）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.action_review_service import ActionReviewService

        grants = await _to_thread(
            _get_service(ActionReviewService).get_grants, account.id
        )
        return _ok(grants)

    @quart_app.put("/account/action-grants")
    async def async_update_action_grants() -> Response:
        """更新后果授权；资金类开关不改变「必须确认」策略。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.action_review_service import ActionReviewService

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            grants = await _to_thread(
                _get_service(ActionReviewService).set_grants, account.id, payload
            )
        except ValueError as exc:
            return _err("invalid_request", str(exc), 400)
        return _ok(grants)

    @quart_app.get("/account/tool-grants")
    async def async_list_tool_grants() -> Response:
        """用户级「以后不再询问」授权列表（按工具，非工具清单展示）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.user_tool_grant_service import UserToolGrantService

        rows = await _to_thread(
            _get_service(UserToolGrantService).list_grants, account.id
        )
        return _ok({"list": rows})

    @quart_app.delete("/account/tool-grants/<tool_name>")
    async def async_revoke_tool_grant(tool_name) -> Response:
        """撤销某个工具的「以后不再询问」授权（恢复逐次确认）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.user_tool_grant_service import UserToolGrantService

        revoked = await _to_thread(
            _get_service(UserToolGrantService).revoke, account.id, tool_name
        )
        return _ok({"revoked": revoked})

    @quart_app.get("/account/undo-current")
    async def async_current_undo() -> Response:
        """当前可撤销的最近一步（无则返回 null）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.agent_undo_service import AgentUndoService

        conversation_id = request.args.get("conversation_id") or None
        entry = await _to_thread(
            _get_service(AgentUndoService).get_current,
            account.id,
            conversation_id,
        )
        if entry is None:
            return _ok(None)
        return _ok(AgentUndoService._serialize(entry))

    @quart_app.post("/account/undo")
    async def async_undo_last_action() -> Response:
        """撤销最近一步；下一步操作后该槽位已被覆盖（404）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.agent_undo_service import AgentUndoService

        payload = await request.get_json(force=True, silent=True) or {}
        conversation_id = str(payload.get("conversation_id") or "").strip() or None
        try:
            result = await _to_thread(
                _get_service(AgentUndoService).undo, account.id, conversation_id
            )
        except NotFoundException:
            return _err("not_found", "没有可撤销的操作", 404)
        return _ok(result)

    @quart_app.get("/metrics")
    async def async_metrics() -> Response:
        """async Prometheus 指标暴露（无需鉴权）。"""
        from internal.service.memory.metrics import render_metrics

        try:
            body_bytes, content_type = await _to_thread(render_metrics)
            return Response(body_bytes, mimetype=content_type, status=200)
        except Exception:
            logging.exception("渲染 Prometheus 指标失败")
            return Response(b"", mimetype="text/plain", status=500)
