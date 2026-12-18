"""Admin 管理端点 Quart 异步迁移（批次 8）。

将 internal/router/router.py 中以下 handler 注册的 Flask 同步端点迁移为
Quart async 端点（挂载到 asgi_app.quart_app）：
- admin_prompt_template_handler      -> PromptSyncService / SystemPromptLibraryService
- admin_builtin_tool_handler        -> BuiltinToolService（get_tool/update_tool 走模块级 DB helper）
- admin_public_ai_feature_handler   -> PublicAIFeatureService（models/update 走模块级 DB helper）
- admin_routing_log_handler         -> RoutingLogService / RoutingLogRetentionService
- admin_resource_entry_handler      -> AdminToolGovernanceService / McpService / SkillService
- admin_recycle_bin_handler         -> RecycleBinService
- admin_cost_stats_handler          -> CostStatsService
- admin_orchestration_flag_handler  -> OrchestrationFeatureFlagService
- admin_audit_log_handler           -> AuditLogService
- admin_orchestration_release_handler -> OrchestrationReleaseCheckService
- admin_upload_file_handler         -> CosService

每个端点函数体内第一行 ``from app.http import asgi_app as a``，
以规避模块导入阶段的循环依赖。管理员操作者上下文通过
``a._resolve_admin_operator()`` 解析（admin.id 作为操作者 ID）。
"""
from dataclasses import asdict
from types import SimpleNamespace
from uuid import UUID

from quart import request

from internal.model.builtin_tool import BuiltinTool, BuiltinToolProvider

_registered = False


def to_timestamp(dt) -> int:
    """将 datetime 转换为秒级时间戳（兼容 None）。"""
    if dt is None:
        return 0
    import datetime as _dt
    if isinstance(dt, _dt.datetime):
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    return int(dt)


def tool_to_dict(tool: BuiltinTool, provider: BuiltinToolProvider | None = None) -> dict:
    """将 BuiltinTool 模型序列化为 dict（原 admin_builtin_tool_handler._tool_to_dict）。"""
    result = {
        "id": str(tool.id),
        "provider_id": str(tool.provider_id),
        "name": tool.name,
        "label": tool.label,
        "description": tool.description,
        "params": tool.params or [],
        "task_keywords": tool.task_keywords or [],
        "python_module": tool.python_module,
        "source": tool.source,
        "enabled": tool.enabled,
        "updated_at": to_timestamp(tool.updated_at),
        "created_at": to_timestamp(tool.created_at),
    }
    if provider is not None:
        result["provider"] = {
            "id": str(provider.id),
            "name": provider.name,
            "label": provider.label,
            "description": provider.description,
            "icon": provider.icon,
            "background": provider.background,
            "category": provider.category,
        }
    return result


def _builtin_tool_detail(tool_id):
    """按 DB 主键读取 builtin 工具详情（与 admin_builtin_tool_handler.get_tool 一致）。

    工具不存在时返回 None。DB 访问走 app_session_scope（进入上下文 + 退出归还
    session），使本函数无论被 `_to_thread` 还是直接调用都安全。
    """
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model.builtin_tool import BuiltinTool, BuiltinToolProvider

    with app_session_scope():
        tool = db.session.get(BuiltinTool, tool_id)
        if tool is None:
            return None
        provider = db.session.get(BuiltinToolProvider, tool.provider_id)
        return tool_to_dict(tool, provider)


def _builtin_tool_update(tool_id, data):
    """编辑 builtin 工具元数据（与 admin_builtin_tool_handler.update_tool 一致）。

    校验失败时返回 ``{"_errors": {...}}``；工具不存在时抛 NotFoundException。
    """
    from internal.exception import NotFoundException
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model.builtin_tool import BuiltinTool, BuiltinToolProvider

    with app_session_scope():
        tool = db.session.get(BuiltinTool, tool_id)
        if tool is None:
            raise NotFoundException(f"builtin 工具 {tool_id} 不存在")

        allowed_fields = {"label", "description", "task_keywords", "icon", "enabled"}
        provided_fields = set(data.keys()) & allowed_fields
        if not provided_fields:
            return {
                "_errors": {"form": ["至少提供 label/description/task_keywords/icon/enabled 中的一个字段"]}
            }
        if "task_keywords" in data:
            kw = data["task_keywords"]
            if not isinstance(kw, list) or not all(isinstance(x, str) for x in kw):
                return {"_errors": {"task_keywords": ["task_keywords 必须是字符串列表"]}}
        if "label" in data and not isinstance(data["label"], str):
            return {"_errors": {"label": ["label 必须是字符串"]}}
        if "description" in data and not isinstance(data["description"], str):
            return {"_errors": {"description": ["description 必须是字符串"]}}
        if "icon" in data and not isinstance(data["icon"], str):
            return {"_errors": {"icon": ["icon 必须是字符串"]}}
        if "enabled" in data and not isinstance(data["enabled"], bool):
            return {"_errors": {"enabled": ["enabled 必须是布尔值"]}}

        if "label" in data:
            tool.label = data["label"]
        if "description" in data:
            tool.description = data["description"]
        if "task_keywords" in data:
            tool.task_keywords = data["task_keywords"]
        if "enabled" in data:
            # 启停内置工具：读侧（BuiltinProviderManager / BuiltinToolService /
            # 向量索引）都已尊重 enabled=False，此前只是缺这条写路径。
            tool.enabled = bool(data["enabled"])
        if "icon" in data:
            provider = db.session.get(BuiltinToolProvider, tool.provider_id)
            if provider is None:
                raise NotFoundException("工具对应的 provider 不存在")
            provider.icon = data["icon"]

        # 管理员一旦编辑，即置 source="custom"：否则下次进程启动时
        # BuiltinToolSyncService 会用 YAML 值无条件覆盖这次编辑（静默丢失）。
        # 对照 prompt 域 PromptSyncService.update_prompt 的同一做法。
        tool.source = "custom"

        db.session.commit()
        db.session.refresh(tool)
        provider = db.session.get(BuiltinToolProvider, tool.provider_id)
        return tool_to_dict(tool, provider)


def _list_available_models(model_type):
    """列出可选模型池配置（与 admin_public_ai_feature_handler.list_available_models 一致）。"""
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model.resource_pool_entity import ResourcePoolConfig

    with app_session_scope():
        query = db.session.query(ResourcePoolConfig).filter_by(status="active")
        if model_type:
            query = query.filter(ResourcePoolConfig.model_type == model_type)
        models = query.order_by(
            ResourcePoolConfig.provider.asc(),
            ResourcePoolConfig.model_name.asc(),
        ).all()
        return [
            {
                "id": str(m.id),
                "label": f"{m.provider} / {m.model_name} ({m.model_type}, {m.tier})",
                "provider": m.provider,
                "model_name": m.model_name,
                "model_type": m.model_type,
                "tier": m.tier,
            }
            for m in models
        ]


def _update_public_ai_feature(feature_key, payload):
    """更新公共 AI 功能配置（与 admin_public_ai_feature_handler.update_feature 一致）。

    - 功能不存在：NotFoundException（404）
    - 模型配置不存在 / 非 active：ValidateErrorException（字段级 400），
      与读取侧「绑定失效则告警降级」互补——保存时就不允许落库无效绑定。
    - model_config_id 传 null / 空串表示解绑，允许。
    """
    from internal.exception import NotFoundException, ValidateErrorException
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model import PublicAIFeatureConfig
    from internal.model.resource_pool_entity import ResourcePoolConfig

    with app_session_scope():
        record = (
            db.session.query(PublicAIFeatureConfig)
            .filter_by(feature_key=feature_key)
            .first()
        )
        if record is None:
            raise NotFoundException(f"功能配置不存在: {feature_key}")

        # 工具计费开关（feature_category=tool）不是 AI 功能：只允许改 billable。
        # 模型/档位写入一律拒绝，避免公共 AI 页的旧入口再次污染计费行。
        is_tool_billing_switch = getattr(record, "feature_category", "") == "tool"
        model_config_id = str(payload.get("model_config_id") or "").strip()
        if is_tool_billing_switch:
            if model_config_id:
                message = "工具计费开关不支持绑定模型"
                raise ValidateErrorException(
                    message, data={"model_config_id": [message]}
                )
            if payload.get("fallback_tier"):
                message = "工具计费开关不支持回退档位"
                raise ValidateErrorException(
                    message, data={"fallback_tier": [message]}
                )
            record.model_config_id = None

        if model_config_id:
            try:
                UUID(model_config_id)
            except ValueError:
                message = f"model_config_id 不合法: {model_config_id}"
                raise ValidateErrorException(
                    message, data={"model_config_id": [message]}
                )
            model = db.session.query(ResourcePoolConfig).filter_by(id=model_config_id).first()
            if model is None:
                message = f"模型配置不存在: {model_config_id}"
                raise ValidateErrorException(
                    message, data={"model_config_id": [message]}
                )
            if (model.status or "").strip().lower() != "active":
                message = (
                    "模型未启用，无法绑定: "
                    f"{model.provider}/{model.model_name}（status={model.status or 'unknown'}）"
                )
                raise ValidateErrorException(
                    message, data={"model_config_id": [message]}
                )
            from internal.service.public_ai_feature_service import (
                BILLING_ONLY_FEATURE_KEYS,
            )

            if record.feature_key in BILLING_ONLY_FEATURE_KEYS:
                message = "该功能仅支持计费开关，不支持绑定模型（模型由对应场景路由自行选择）"
                raise ValidateErrorException(
                    message, data={"model_config_id": [message]}
                )
            if not _is_model_type_compatible(
                getattr(record, "model_type", "chat") or "chat",
                getattr(model, "model_type", None)
                or getattr(record, "model_type", "chat"),
            ):
                message = (
                    f"模型类型不匹配：功能需要 {getattr(record, 'model_type', 'chat')}，"
                    f"所选模型为 {getattr(model, 'model_type', 'chat')}"
                )
                raise ValidateErrorException(
                    message, data={"model_config_id": [message]}
                )
            record.model_config_id = model_config_id
        else:
            record.model_config_id = None

        # 未显式传 enabled 时保持原值：工具计费页只改 billable，不应把
        # 一个已停用/停用的记录悄悄重新启用。
        enabled_value = payload.get("enabled")
        if enabled_value is not None:
            record.enabled = bool(enabled_value)
        if payload.get("fallback_tier"):
            record.fallback_tier = payload["fallback_tier"]
        billable_value = payload.get("billable")
        if billable_value is not None:
            record.billable = bool(billable_value)

        # extra_config 合并透传（如 media_fetch.max_bytes_fallback 等扩展参数）：
        # 未显式传入时保持不变，避免清空既有扩展配置。
        extra_config = payload.get("extra_config")
        if extra_config is not None and isinstance(extra_config, dict):
            current = dict(record.extra_config or {})
            current.update(extra_config)
            record.extra_config = current

        db.session.commit()
        db.session.refresh(record)
        if billable_value is not None:
            # 计费闸门唯一判据带 60s 进程缓存：保存后立即失效，避免「改了开关
            # 还要等一分钟才生效」的错觉（其他 worker 进程仍受 60s TTL 约束）。
            from internal.service.resource_billing_service import (
                clear_feature_billable_cache,
            )

            clear_feature_billable_cache()
        return record


# 模型池类型别名映射：功能的 model_type 与模型池类型存在历史别名差异，
# 用于批量绑定/预览时把"可选模型"与"目标功能"按同族对齐，防止类型错配。
_MODEL_TYPE_ALIASES = {
    "image": {"image", "image_generation", "text_to_image"},
    "audio": {"audio", "speech_to_text", "tts", "asr"},
}


def _is_model_type_compatible(feature_type: str, model_type: str) -> bool:
    """判断目标模型的 model_type 是否可用于该功能类型（含别名同族判定）。"""
    normalized_feature_type = (feature_type or "chat").strip().lower()
    normalized_model_type = (model_type or "").strip().lower()
    if not normalized_model_type:
        return False
    if normalized_model_type == normalized_feature_type:
        return True
    family = _MODEL_TYPE_ALIASES.get(normalized_feature_type)
    if family is not None:
        return normalized_model_type in family
    family = _MODEL_TYPE_ALIASES.get(normalized_model_type)
    if family is not None:
        return normalized_feature_type in family
    return False


def _resolve_target_model(model_config_id: str) -> dict:
    """解析目标模型配置并返回字段快照（不存在/非 active 时抛 FailException）。

    返回 dict 而非 ORM 实例：调用方可能在退出 app_context 后继续使用其字段，
    避免 DetachedInstanceError / session 关闭导致的运行时 500。
    """
    from internal.exception import FailException
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model.resource_pool_entity import ResourcePoolConfig

    with app_session_scope():
        model = db.session.query(ResourcePoolConfig).filter_by(id=model_config_id).first()
        if model is None:
            raise FailException(f"模型配置不存在: {model_config_id}")
        if model.status != "active":
            raise FailException(f"模型未启用，无法批量绑定: {model.provider}/{model.model_name}")
        return {
            "id": str(model.id),
            "provider": model.provider,
            "model_name": model.model_name,
            "model_type": model.model_type,
            "tier": model.tier,
            "status": model.status,
        }


def _batch_bind_feature_model(_model_type, model_config_id, fallback_tier=""):
    """把某模型类型下所有启用的公共 AI 功能批量绑定到目标模型。

    返回统计与受影响功能明细：
        {"updated": int, "skipped": int, "items": [{feature_key, feature_name, ...}]}
    类型错配的功能会跳过并计入 skipped；目标模型不存在/未启用时抛 FailException。
    """
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model import PublicAIFeatureConfig

    model = _resolve_target_model(model_config_id)
    target_model_type = model["model_type"]
    updated = 0
    skipped = 0
    items = []
    with app_session_scope():
        records = (
            db.session.query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.enabled.is_(True))
            # 工具计费开关不是 AI 功能：一键配置绝不绑定它们（model_type=billing
            # 已天然不匹配，这里再用分类过滤一层，防止未来误改 model_type）。
            .filter(PublicAIFeatureConfig.feature_category != "tool")
            .order_by(
                PublicAIFeatureConfig.feature_category.asc(),
                PublicAIFeatureConfig.feature_key.asc(),
            )
            .all()
        )
        for record in records:
            from internal.service.public_ai_feature_service import (
                BILLING_ONLY_FEATURE_KEYS,
            )

            if record.feature_key in BILLING_ONLY_FEATURE_KEYS:
                skipped += 1
                continue
            if not _is_model_type_compatible(record.model_type, target_model_type):
                skipped += 1
                continue
            changed = False
            if record.model_config_id != model_config_id:
                record.model_config_id = model_config_id
                changed = True
            if fallback_tier and record.fallback_tier != fallback_tier:
                record.fallback_tier = fallback_tier
                changed = True
            items.append(
                {
                    "feature_key": record.feature_key,
                    "feature_name": record.feature_name,
                    "feature_category": record.feature_category,
                    "model_type": record.model_type,
                    "model_config_id": str(record.model_config_id) if record.model_config_id else None,
                    "fallback_tier": record.fallback_tier,
                    "enabled": record.enabled,
                }
            )
            if changed:
                updated += 1
        db.session.commit()
    return {"updated": updated, "skipped": skipped, "items": items, "model": model}


def _preview_batch_bind_feature_model(_model_type, model_config_id):
    """预览批量绑定将影响的功能（不做任何写操作）。

    返回与 ``_batch_bind_feature_model`` 相同结构，updated/skipped 为预估结果。
    """
    from internal.extension.database_extension import db
    from internal.lib.runtime_context import app_session_scope
    from internal.model import PublicAIFeatureConfig

    model = _resolve_target_model(model_config_id)
    target_model_type = model["model_type"]
    updated = 0
    skipped = 0
    items = []
    with app_session_scope():
        records = (
            db.session.query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.enabled.is_(True))
            # 工具计费开关不是 AI 功能：一键配置绝不绑定它们（model_type=billing
            # 已天然不匹配，这里再用分类过滤一层，防止未来误改 model_type）。
            .filter(PublicAIFeatureConfig.feature_category != "tool")
            .order_by(
                PublicAIFeatureConfig.feature_category.asc(),
                PublicAIFeatureConfig.feature_key.asc(),
            )
            .all()
        )
        for record in records:
            from internal.service.public_ai_feature_service import (
                BILLING_ONLY_FEATURE_KEYS,
            )

            if record.feature_key in BILLING_ONLY_FEATURE_KEYS:
                skipped += 1
                continue
            if not _is_model_type_compatible(record.model_type, target_model_type):
                skipped += 1
                continue
            updated += 1
            items.append(
                {
                    "feature_key": record.feature_key,
                    "feature_name": record.feature_name,
                    "feature_category": record.feature_category,
                    "model_type": record.model_type,
                    "model_config_id": str(record.model_config_id) if record.model_config_id else None,
                    "fallback_tier": record.fallback_tier,
                    "enabled": record.enabled,
                }
            )
    return {"updated": updated, "skipped": skipped, "items": items, "model": model}


def _fetch_desktop_update_latest(feed_url: str) -> dict:
    """拉取更新包目录下的 latest.yml，解析最新版本信息供 admin 核对。

    这是「管理员检查是否有更新」的读取路径：读的是客户端检查更新时的同一份
    latest.yml，因此展示结果即客户端将看到的版本与更新内容。
    """
    import requests
    import yaml

    base = str(feed_url or "").strip().rstrip("/")
    latest_url = f"{base}/latest.yml"
    resp = requests.get(latest_url, timeout=15)
    resp.raise_for_status()
    meta = yaml.safe_load(resp.text) or {}
    files = meta.get("files") if isinstance(meta.get("files"), list) else []
    first_file = files[0] if files else {}
    return {
        "ok": True,
        "feed_url": base,
        "latest_url": latest_url,
        "latest_version": str(meta.get("version") or ""),
        "release_notes": str(meta.get("releaseNotes") or ""),
        "release_date": str(meta.get("releaseDate") or ""),
        "package_path": str(meta.get("path") or first_file.get("url") or ""),
    }


def register_routes(quart_app):
    """把批次 8 的 Admin 端点注册到 quart_app（幂等，重复调用直接返回）。"""
    global _registered
    if _registered:
        return
    _registered = True

    def _int_arg(name, default):
        raw = request.args.get(name)
        try:
            return int(raw) if raw not in (None, "") else default
        except (TypeError, ValueError):
            return default

    def _pagination_args():
        try:
            current_page = max(int(request.args.get("current_page", 1)), 1)
        except (TypeError, ValueError):
            current_page = 1
        try:
            page_size = max(min(int(request.args.get("page_size", 20)), 50), 1)
        except (TypeError, ValueError):
            page_size = 20
        keyword = (request.args.get("keyword") or "").strip()
        return current_page, page_size, keyword

    # ------------------------------------------------------------------
    # admin_prompt_template_handler -> PromptSyncService / SystemPromptLibraryService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/prompt-templates")
    async def admin_prompt_template_list():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_prompt_template_schema import PromptTemplateListSchema
        from internal.service.prompt_sync_service import PromptSyncService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        category = (request.args.get("category") or "").strip() or None
        items = await a._to_thread(a._get_service(PromptSyncService).list_prompts, category=category)
        items += await a._to_thread(
            a._get_service(SystemPromptLibraryService).list_managed_prompts, category=category
        )
        return a._ok(PromptTemplateListSchema().dump({"items": items}))

    @quart_app.get("/admin/prompt-templates/<string:prompt_key>")
    async def admin_prompt_template_get(prompt_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_prompt_template_schema import PromptTemplateDetailSchema
        from internal.service.prompt_sync_service import PromptSyncService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        yaml_prompts = await a._to_thread(
            a._get_service(SystemPromptLibraryService).load_yaml_prompts
        )
        if prompt_key in yaml_prompts:
            detail = await a._to_thread(
                a._get_service(SystemPromptLibraryService).get_managed_prompt_detail, prompt_key
            )
        else:
            detail = await a._to_thread(
                a._get_service(PromptSyncService).get_prompt_detail, prompt_key
            )
        if detail is None:
            return a._json_resp(code="not_found", message="Prompt 模板不存在", status=404)
        return a._ok(PromptTemplateDetailSchema().dump(detail))

    @quart_app.patch("/admin/prompt-templates/<string:prompt_key>")
    async def admin_prompt_template_update(prompt_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_prompt_template_schema import PromptTemplateDetailSchema
        from internal.service.prompt_sync_service import PromptSyncService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        payload = await request.get_json(force=True, silent=True) or {}
        content = payload.get("content")
        description = payload.get("description")
        enabled = payload.get("enabled")

        yaml_prompts = await a._to_thread(
            a._get_service(SystemPromptLibraryService).load_yaml_prompts
        )
        if prompt_key in yaml_prompts:
            result = await a._to_thread(
                a._get_service(SystemPromptLibraryService).update_managed_prompt,
                prompt_key,
                content=content,
                description=description,
                enabled=enabled,
            )
        else:
            result = await a._to_thread(
                a._get_service(PromptSyncService).update_prompt,
                prompt_key,
                content=content,
                description=description,
                enabled=enabled,
            )
        if result is None:
            return a._json_resp(code="not_found", message="Prompt 模板不存在", status=404)
        return a._ok(PromptTemplateDetailSchema().dump(result))

    @quart_app.post("/admin/prompt-templates/<string:prompt_key>/reset")
    async def admin_prompt_template_reset(prompt_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_prompt_template_schema import PromptTemplateDetailSchema
        from internal.service.prompt_sync_service import PromptSyncService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        yaml_prompts = await a._to_thread(
            a._get_service(SystemPromptLibraryService).load_yaml_prompts
        )
        if prompt_key in yaml_prompts:
            result = await a._to_thread(
                a._get_service(SystemPromptLibraryService).reset_managed_prompt, prompt_key
            )
        else:
            result = await a._to_thread(
                a._get_service(PromptSyncService).reset_prompt, prompt_key
            )
        if result is None:
            return a._json_resp(code="not_found", message="Prompt 模板不存在", status=404)
        return a._ok(PromptTemplateDetailSchema().dump(result))

    @quart_app.delete("/admin/prompt-templates/<string:prompt_key>")
    async def admin_prompt_template_delete(prompt_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        yaml_prompts = await a._to_thread(
            a._get_service(SystemPromptLibraryService).load_yaml_prompts
        )
        if prompt_key not in yaml_prompts:
            return a._json_resp(
                code="validate_error",
                message="该提示词为 prompt_template 表来源，不支持删除",
                data={"prompt_key": ["该提示词为 prompt_template 表来源，不支持删除"]},
                status=400,
            )
        payload = await request.get_json(force=True, silent=True) or {}
        deleted = await a._to_thread(
            a._get_service(SystemPromptLibraryService).delete_managed_prompt,
            prompt_key,
            deleted_by=account.id,
            retention_days=payload.get("retention_days"),
        )
        if not deleted:
            return a._json_resp(code="not_found", message="Prompt 模板不存在", status=404)
        return a._ok({"prompt_key": prompt_key})

    # ------------------------------------------------------------------
    # admin_builtin_tool_handler -> BuiltinToolService（详情/编辑走模块级 DB helper）
    # ------------------------------------------------------------------
    @quart_app.get("/admin/builtin-tools")
    async def admin_builtin_tools():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        result = await a._to_thread(a._get_service(BuiltinToolService).get_builtin_tools)
        return a._ok(result)

    @quart_app.get("/admin/builtin-tools/categories")
    async def admin_builtin_tool_categories():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        result = await a._to_thread(a._get_service(BuiltinToolService).get_categories)
        return a._ok(result)

    @quart_app.get("/admin/builtin-tools/<uuid:tool_id>")
    async def admin_builtin_tool_detail(tool_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        result = await a._to_thread(_builtin_tool_detail, tool_id)
        if result is None:
            return a._json_resp(
                code="not_found", message=f"builtin 工具 {tool_id} 不存在", status=404
            )
        return a._ok(result)

    @quart_app.patch("/admin/builtin-tools/<uuid:tool_id>")
    async def admin_builtin_tool_update(tool_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import NotFoundException

        data = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(_builtin_tool_update, tool_id, data)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        if isinstance(result, dict) and "_errors" in result:
            errors = result["_errors"]
            first_msg = next(iter(errors.values()))[0]
            return a._json_resp(code="validate_error", message=first_msg, data=errors, status=400)
        return a._ok(result)

    # ------------------------------------------------------------------
    # 内置工具凭证（第三方密钥，如搜索类）——体检：搜索密钥收编 admin
    # ------------------------------------------------------------------
    @quart_app.get("/admin/builtin-tools/credential-providers")
    async def admin_builtin_tool_credential_providers():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.builtin_tool_credential_service import (
            BuiltinToolCredentialService,
        )

        result = await a._to_thread(
            a._get_service(BuiltinToolCredentialService).list_providers
        )
        return a._ok({"list": result})

    @quart_app.put("/admin/builtin-tools/credential-providers/<string:provider_name>")
    async def admin_builtin_tool_credential_update(provider_name):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.builtin_tool_credential_service import (
            BuiltinToolCredentialService,
        )

        data = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(
                a._get_service(BuiltinToolCredentialService).update_provider_credentials,
                provider_name,
                data.get("credentials") or {},
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/admin/builtin-tools/credential-providers/<string:provider_name>/probe")
    async def admin_builtin_tool_credential_probe(provider_name):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.builtin_tool_credential_service import (
            BuiltinToolCredentialService,
        )

        try:
            result = await a._to_thread(
                a._get_service(BuiltinToolCredentialService).probe_provider,
                provider_name,
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin_public_ai_feature_handler -> PublicAIFeatureService（models/update 走模块级 DB helper）
    # ------------------------------------------------------------------
    @quart_app.get("/admin/public-ai-features")
    async def admin_public_ai_feature_list():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_public_ai_feature_schema import PublicAIFeatureListSchema
        from internal.service.public_ai_feature_service import PublicAIFeatureService

        category = (request.args.get("category") or "").strip()
        enabled = (request.args.get("enabled") or "").strip()
        model_type = (request.args.get("model_type") or "").strip()
        billable = (request.args.get("billable") or "").strip().lower()
        deprecated = (request.args.get("deprecated") or "").strip().lower()

        items = await a._to_thread(a._get_service(PublicAIFeatureService).list_all_features)
        if category:
            items = [item for item in items if item.feature_category == category]
        if enabled == "true":
            items = [item for item in items if item.enabled]
        elif enabled == "false":
            items = [item for item in items if not item.enabled]
        if model_type:
            items = [item for item in items if item.model_type == model_type]
        if billable in ("true", "false"):
            items = [item for item in items if bool(item.billable) == (billable == "true")]
        if deprecated in ("true", "false"):
            items = [item for item in items if bool(item.deprecated) == (deprecated == "true")]
        return a._ok(PublicAIFeatureListSchema().dump({"items": items, "total": len(items)}))

    @quart_app.get("/admin/tool-billing-switches")
    async def admin_tool_billing_switch_list():
        """工具计费开关（不是公共 AI 功能）。

        唯一用途：驱动「工具管理 → 凭证与计费 → 谁来付钱」。它们与公共 AI 配置
        共用 `feature_billable` 闸门，但不出现在模型绑定目录/一键配置中。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_public_ai_feature_schema import PublicAIFeatureListSchema
        from internal.service.public_ai_feature_service import PublicAIFeatureService

        items = await a._to_thread(
            a._get_service(PublicAIFeatureService).list_tool_billing_switches
        )
        return a._ok(PublicAIFeatureListSchema().dump({"items": items, "total": len(items)}))

    @quart_app.get("/admin/public-ai-features/models")
    async def admin_public_ai_feature_models():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        model_type = (request.args.get("model_type") or "").strip()
        items = await a._to_thread(_list_available_models, model_type)
        return a._ok({"items": items})

    @quart_app.get("/admin/public-ai-features/<string:feature_key>")
    async def admin_public_ai_feature_get(feature_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_public_ai_feature_schema import PublicAIFeatureItemSchema
        from internal.service.public_ai_feature_service import PublicAIFeatureService

        record = await a._to_thread(
            a._get_service(PublicAIFeatureService).get_feature_config, feature_key
        )
        if record is None:
            return a._json_resp(
                code="not_found", message=f"功能配置不存在: {feature_key}", status=404
            )
        return a._ok(PublicAIFeatureItemSchema().dump(record))

    @quart_app.patch("/admin/public-ai-features/<string:feature_key>")
    async def admin_public_ai_feature_update(feature_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import (
            FailException,
            NotFoundException,
            ValidateErrorException,
        )
        from internal.schema.admin_public_ai_feature_schema import PublicAIFeatureItemSchema

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            record = await a._to_thread(_update_public_ai_feature, feature_key, payload)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(
                code="validate_error",
                message=str(exc),
                data=exc.data,
                status=400,
            )
        except FailException as exc:
            return a._json_resp(code="fail", message=str(exc), status=400)
        return a._ok(PublicAIFeatureItemSchema().dump(record))

    @quart_app.post("/admin/public-ai-features/batch-bind/preview")
    async def admin_public_ai_feature_batch_bind_preview():
        """预览批量绑定：返回将受影响的功能清单（不写库）。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import FailException

        payload = await request.get_json(force=True, silent=True) or {}
        model_config_id = str(payload.get("model_config_id") or "").strip()
        if not model_config_id:
            return a._json_resp(code="validate_error", message="model_config_id 不能为空", status=400)
        try:
            result = await a._to_thread(
                _preview_batch_bind_feature_model,
                str(payload.get("model_type") or "").strip() or None,
                model_config_id,
            )
        except FailException as exc:
            return a._json_resp(code="fail", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.post("/admin/public-ai-features/batch-bind")
    async def admin_public_ai_feature_batch_bind():
        """一键配置：把某模型类型下所有启用的公共 AI 功能批量绑定到目标模型。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import FailException

        payload = await request.get_json(force=True, silent=True) or {}
        model_config_id = str(payload.get("model_config_id") or "").strip()
        if not model_config_id:
            return a._json_resp(code="validate_error", message="model_config_id 不能为空", status=400)
        try:
            result = await a._to_thread(
                _batch_bind_feature_model,
                str(payload.get("model_type") or "").strip() or None,
                model_config_id,
                str(payload.get("fallback_tier") or "").strip(),
            )
        except FailException as exc:
            return a._json_resp(code="fail", message=str(exc), status=400)
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin_routing_log_handler -> RoutingLogService / RoutingLogRetentionService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/routing-logs")
    async def admin_routing_log_list():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_routing_log_schema import RoutingLogPageResp
        from internal.service.routing_log_service import RoutingLogService

        raw_account_id = request.args.get("account_id") or ""
        try:
            account_id = UUID(raw_account_id) if raw_account_id else None
        except (TypeError, ValueError):
            return a._json_resp(
                code="validate_error",
                message="account_id 参数无效",
                data={"account_id": ["account_id 参数无效"]},
                status=400,
            )

        result = await a._to_thread(
            a._get_service(RoutingLogService).page,
            page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
            account_id=account_id,
            status=request.args.get("status") or None,
            agent_id=request.args.get("agent_id") or None,
            agent_pool=request.args.get("agent_pool") or None,
            tool_name=request.args.get("tool_name") or None,
            tool_pool=request.args.get("tool_pool") or None,
            model_id=request.args.get("model_id") or None,
            key_id=request.args.get("key_id") or None,
            invoke_from=request.args.get("invoke_from") or None,
            start_at=request.args.get("start_at") or None,
            end_at=request.args.get("end_at") or None,
        )
        return a._ok(RoutingLogPageResp().dump(result))

    @quart_app.get("/admin/routing-logs/<uuid:log_id>")
    async def admin_routing_log_detail(log_id):
        """单条路由日志全量详情。

        列表接口会裁剪 `routing_decision` 中的 tool_subset 明细（单条最大 ~100KB），
        详情抽屉/排查需要完整字段时按 ID 拉取本接口。
        注意：前端 RoutingLogsView.vue 的详情抽屉当前仍直接复用列表行数据，
        本接口的接线待该页面改造为按需拉取（不在本包文件边界内）。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_routing_log_schema import RoutingLogResp
        from internal.service.routing_log_service import RoutingLogService

        result = await a._to_thread(
            a._get_service(RoutingLogService).detail,
            log_id,
        )
        if result is None:
            return a._json_resp(code="not_found", message="路由日志不存在", status=404)
        return a._ok(RoutingLogResp().dump(result))

    @quart_app.get("/admin/routing-logs/stats")
    async def admin_routing_log_stats():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.routing_log_service import RoutingLogService

        result = await a._to_thread(
            a._get_service(RoutingLogService).stats_overview,
            start_at=request.args.get("start_at") or None,
            end_at=request.args.get("end_at") or None,
            status=request.args.get("status") or None,
            invoke_from=request.args.get("invoke_from") or None,
        )
        return a._ok(result)

    @quart_app.get("/admin/routing-logs/trend")
    async def admin_routing_log_trend():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.routing_log_service import RoutingLogService

        result = await a._to_thread(
            a._get_service(RoutingLogService).trend,
            start_at=request.args.get("start_at") or None,
            end_at=request.args.get("end_at") or None,
            granularity=request.args.get("granularity") or "day",
            status=request.args.get("status") or None,
            invoke_from=request.args.get("invoke_from") or None,
        )
        return a._ok(result)

    @quart_app.get("/admin/routing-logs/distribution")
    async def admin_routing_log_distribution():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.routing_log_service import RoutingLogService

        try:
            result = await a._to_thread(
                a._get_service(RoutingLogService).distribution,
                start_at=request.args.get("start_at") or None,
                end_at=request.args.get("end_at") or None,
                dimension=request.args.get("dimension") or "execution_mode",
                limit=_int_arg("limit", 20),
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.get("/admin/routing-logs/retention")
    async def admin_routing_log_retention_get():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_routing_log_schema import RoutingLogRetentionResp
        from internal.service.routing_log_retention_service import RoutingLogRetentionService

        result = await a._to_thread(a._get_service(RoutingLogRetentionService).describe)
        return a._ok(RoutingLogRetentionResp().dump(result))

    @quart_app.post("/admin/routing-logs/retention")
    async def admin_routing_log_retention_set():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_routing_log_schema import RoutingLogRetentionResp
        from internal.service.routing_log_retention_service import RoutingLogRetentionService

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            retention_days = int(payload.get("retention_days"))
        except (TypeError, ValueError):
            return a._json_resp(
                code="validate_error",
                message="retention_days 必须是整数",
                data={"retention_days": ["retention_days 必须是整数"]},
                status=400,
            )
        current = await a._to_thread(a._get_service(RoutingLogRetentionService).describe)
        redaction_enabled = (
            bool(payload.get("redaction_enabled"))
            if "redaction_enabled" in payload
            else bool(current.get("redaction_enabled"))
        )
        try:
            settings = await a._to_thread(
                a._get_service(RoutingLogRetentionService).set_settings,
                retention_days=retention_days,
                redaction_enabled=redaction_enabled,
                admin_user_id=UUID(str(account.id)),
            )
        except ValueError as exc:
            return a._json_resp(code="fail", message=str(exc), status=400)
        return a._ok(RoutingLogRetentionResp().dump({**current, **settings}))

    # ------------------------------------------------------------------
    # admin_resource_entry_handler -> AdminToolGovernanceService / McpService / SkillService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/tools")
    async def admin_resource_entry_tools():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.admin_tool_governance_service import AdminToolGovernanceService

        current_page, page_size, keyword = _pagination_args()
        result = await a._to_thread(
            a._get_service(AdminToolGovernanceService).list_policies,
            source_type="api_tool",
            current_page=current_page,
            page_size=page_size,
            keyword=keyword,
        )
        return a._ok(result)

    @quart_app.get("/admin/mcp")
    async def admin_resource_entry_mcp():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.mcp_schema import McpProviderResp
        from internal.service.mcp_service import McpService

        req = SimpleNamespace(
            current_page=a._field(_int_arg("current_page", 1), 1),
            page_size=a._field(_int_arg("page_size", 20), 20),
            search_word=a._field(request.args.get("search_word"), None),
            category=a._field(request.args.get("category"), None),
        )
        providers, paginator = await a._to_thread(
            a._get_service(McpService).get_admin_mcp_providers_with_page, req
        )
        resp = McpProviderResp(many=True)
        return a._ok({"list": resp.dump(providers), "paginator": asdict(paginator)})

    @quart_app.get("/admin/skills")
    async def admin_resource_entry_skills():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        # 分页参数统一走 _pagination_args（page>=1、page_size 1~50），
        # 与全站 PaginatorReq 上限一致，避免 page_size=100000 拖垮查询。
        current_page, page_size, _keyword = _pagination_args()
        req = SimpleNamespace(
            current_page=a._field(current_page, 1),
            page_size=a._field(page_size, 20),
            search_word=a._field(request.args.get("search_word"), None),
            category=a._field(request.args.get("category"), None),
        )
        skills, paginator = await a._to_thread(
            a._get_service(SkillService).get_skill_packages_with_page, req
        )
        resp = SkillPackageResp(many=True)
        return a._ok({"list": resp.dump(skills), "paginator": asdict(paginator)})

    # ------------------------------------------------------------------
    # admin_recycle_bin_handler -> RecycleBinService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/recycle-bin")
    async def admin_recycle_bin_list():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.recycle_bin_schema import RecycleBinListSchema
        from internal.service.recycle_bin_service import RecycleBinService

        result = await a._to_thread(
            a._get_service(RecycleBinService).list_items,
            page=_int_arg("page", 1),
            page_size=_int_arg("page_size", 20),
            resource_type=request.args.get("resource_type") or None,
            # 空串/缺省表示全部状态；显式传 pending/expired/restored 过滤
            status=(request.args.get("status") or "").strip() or None,
            search_word=request.args.get("search_word") or "",
            # 隔离策略：admin 回收站默认只展示 admin 删除的系统资源，
            # 与用户回收站（user/agent）互不混用；显式传参可覆盖
            deleted_by_type=request.args.get("deleted_by_type") or "admin",
        )
        return a._ok(RecycleBinListSchema().dump(result))

    @quart_app.get("/admin/recycle-bin/overview")
    async def admin_recycle_bin_overview():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.recycle_bin_service import RecycleBinService

        result = await a._to_thread(
            a._get_service(RecycleBinService).overview,
            resource_type=request.args.get("resource_type") or None,
            status=(request.args.get("status") or "").strip() or None,
            search_word=request.args.get("search_word") or "",
            deleted_by_type=request.args.get("deleted_by_type") or "admin",
        )
        return a._ok(result)

    @quart_app.get("/admin/recycle-bin/<int:item_id>")
    async def admin_recycle_bin_get(item_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.schema.recycle_bin_schema import RecycleBinDetailSchema
        from internal.service.recycle_bin_service import RecycleBinService

        try:
            item = await a._to_thread(a._get_service(RecycleBinService).get_item, item_id)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        return a._ok(RecycleBinDetailSchema().dump(item))

    @quart_app.delete("/admin/recycle-bin/expired")
    async def admin_recycle_bin_cleanup_expired():
        """一键清理所有已销毁（expired）的回收站记录，终止无限堆积。"""
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from quart import request

        from internal.service.recycle_bin_service import RecycleBinService

        payload = {}
        raw_body = await request.get_json(silent=True)
        if isinstance(raw_body, dict):
            payload = raw_body
        result = await a._to_thread(
            lambda: a._get_service(RecycleBinService).purge_and_cleanup_expired(
                deleted_by_type=payload.get("deleted_by_type") or None
            )
        )
        return a._ok(result)

    @quart_app.delete("/admin/recycle-bin/<int:item_id>")
    async def admin_recycle_bin_purge(item_id):
        """管理员主动彻底删除回收站条目（不可恢复），立即释放云端容量。"""
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import (
            FailException,
            NotFoundException,
            ValidateErrorException,
        )
        from internal.service.recycle_bin_service import RecycleBinService

        try:
            result = await a._to_thread(
                a._get_service(RecycleBinService).purge_admin_item,
                item_id,
                admin_user_id=operator.id,
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        except FailException as exc:
            return a._json_resp(code="internal_error", message=str(exc), status=500)
        return a._ok(result)

    @quart_app.post("/admin/recycle-bin/<int:item_id>/restore")
    async def admin_recycle_bin_restore(item_id):
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.exception import NotFoundException, ValidateErrorException
        from internal.schema.recycle_bin_schema import RecycleBinDetailSchema
        from internal.service.recycle_bin_service import RecycleBinService

        try:
            item = await a._to_thread(
                a._get_service(RecycleBinService).restore_item,
                item_id,
                admin_user_id=operator.id,
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(RecycleBinDetailSchema().dump(item))

    # ------------------------------------------------------------------
    # admin_cost_stats_handler -> CostStatsService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/cost-stats/overview")
    async def admin_cost_stats_overview():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_cost_stats_schema import CostStatsOverviewResp
        from internal.service.cost_stats_service import CostStatsService

        result = await a._to_thread(
            a._get_service(CostStatsService).overview,
            start_at=_int_arg("start_at", 0) or None,
            end_at=_int_arg("end_at", 0) or None,
        )
        return a._ok(CostStatsOverviewResp().dump(result))

    @quart_app.get("/admin/cost-stats/by-dimension")
    async def admin_cost_stats_by_dimension():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_cost_stats_schema import CostStatsByDimensionResp
        from internal.service.cost_stats_service import CostStatsService

        try:
            result = await a._to_thread(
                a._get_service(CostStatsService).by_dimension,
                dimension=request.args.get("dimension") or "user",
                start_at=_int_arg("start_at", 0) or None,
                end_at=_int_arg("end_at", 0) or None,
                limit=_int_arg("limit", 10) or 10,
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(CostStatsByDimensionResp().dump(result))

    @quart_app.get("/admin/cost-stats/timeseries")
    async def admin_cost_stats_timeseries():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_cost_stats_schema import CostStatsTimeseriesResp
        from internal.service.cost_stats_service import CostStatsService

        try:
            result = await a._to_thread(
                a._get_service(CostStatsService).timeseries,
                granularity=request.args.get("granularity") or "day",
                start_at=_int_arg("start_at", 0) or None,
                end_at=_int_arg("end_at", 0) or None,
                # 前端传所在时区偏移（分钟，UTC 东为正），日/小时分桶按本地自然日对齐
                tz_offset_minutes=_int_arg("tz_offset_minutes", 0) or 0,
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(CostStatsTimeseriesResp().dump(result))

    # ------------------------------------------------------------------
    # admin_orchestration_flag_handler -> OrchestrationFeatureFlagService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/orchestration-flags")
    async def admin_orchestration_flag_list():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("orchestration_flag:read")
        if err is not None:
            return err

        from internal.schema.admin_orchestration_flag_schema import OrchestrationFlagResp
        from internal.service.orchestration_feature_flag_service import (
            OrchestrationFeatureFlagService,
        )

        flags = await a._to_thread(a._get_service(OrchestrationFeatureFlagService).list_flags)
        return a._ok(OrchestrationFlagResp(many=True).dump(flags))

    @quart_app.post("/admin/orchestration-flags/<string:code>")
    async def admin_orchestration_flag_update(code):
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("orchestration_flag:update")
        if err is not None:
            return err

        from internal.schema.admin_orchestration_flag_schema import OrchestrationFlagResp
        from internal.service.orchestration_feature_flag_service import (
            OrchestrationFeatureFlagService,
        )

        payload = await request.get_json(force=True, silent=True) or {}
        enabled = bool(payload.get("enabled", False))

        from internal.service.auth_switch_service import (
            AUTH_CODES,
            validate_auth_switch_combination,
        )

        if code in AUTH_CODES:
            from internal.service.auth_switch_service import get_auth_switches

            switches = await a._to_thread(get_auth_switches)
            switches[code] = enabled
            err = validate_auth_switch_combination(switches)
            if err is not None:
                return a._json_resp(
                    code="validate_error", message=err, data={"code": [err]}, status=400
                )

        try:
            result = await a._to_thread(
                a._get_service(OrchestrationFeatureFlagService).update_flag,
                code=code,
                enabled=enabled,
                operator_id=UUID(str(admin["id"])),
            )
        except ValueError as exc:
            return a._json_resp(code="fail", message=str(exc), status=400)
        return a._ok(OrchestrationFlagResp().dump(result))

    # ------------------------------------------------------------------
    # admin_audit_log_handler -> AuditLogService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/audit-logs")
    async def admin_audit_log_list():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_audit_log_schema import AuditLogPageResp
        from internal.service.audit_log_service import AuditLogService

        result = await a._to_thread(
            a._get_service(AuditLogService).list_audit_logs,
            action=request.args.get("action") or "",
            resource_type=request.args.get("resource_type") or "",
            admin_user_id=request.args.get("admin_user_id") or "",
            start_time=_int_arg("start_time", 0) or None,
            end_time=_int_arg("end_time", 0) or None,
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        return a._ok(AuditLogPageResp().dump(result))

    @quart_app.get("/admin/audit-logs/overview")
    async def admin_audit_log_overview():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.audit_log_service import AuditLogService

        result = await a._to_thread(
            a._get_service(AuditLogService).overview,
            action=request.args.get("action") or "",
            resource_type=request.args.get("resource_type") or "",
            start_time=_int_arg("start_time", 0) or None,
            end_time=_int_arg("end_time", 0) or None,
        )
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin_approval_insights -> ApprovalInsightsService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/approval-insights")
    async def admin_approval_insights():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("tool_governance:read")
        if err is not None:
            return err

        from internal.service.approval_insights_service import ApprovalInsightsService

        try:
            days = max(1, min(int(request.args.get("days", 90)), 365))
        except (TypeError, ValueError):
            days = 90
        result = await a._to_thread(
            a._get_service(ApprovalInsightsService).analyze_recent,
            days=days,
        )
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin_orchestration_release_handler -> OrchestrationReleaseCheckService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/orchestration-release-check")
    async def admin_orchestration_release_check():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.admin_orchestration_release_schema import OrchestrationReleaseCheckResp
        from internal.service.orchestration_release_check_service import (
            OrchestrationReleaseCheckService,
        )

        report = await a._to_thread(
            a._get_service(OrchestrationReleaseCheckService).build_report
        )
        return a._ok(OrchestrationReleaseCheckResp().dump(report))

    # ------------------------------------------------------------------
    # admin_upload_file_handler -> CosService
    # ------------------------------------------------------------------
    @quart_app.post("/admin/upload-files/image")
    async def admin_upload_file_image():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import CosService

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return a._json_resp(
                code="validate_error",
                message="上传图片不能为空",
                data={"file": ["上传图片不能为空"]},
                status=400,
            )
        upload_file = await a._to_thread(a._get_service(CosService).upload_file, file, True)
        image_url = await a._to_thread(a._get_service(CosService).get_file_url, upload_file.key)
        return a._ok({"image_url": image_url})

    # ------------------------------------------------------------------
    # admin store 只读镜像：让 admin 商店页走 admin 凭证，不依赖用户域接口
    # ------------------------------------------------------------------
    @quart_app.get("/admin/store/builtin-tools")
    async def admin_store_builtin_tools():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        result = await a._to_thread(a._get_service(BuiltinToolService).get_builtin_tools)
        return a._ok(result)

    @quart_app.get("/admin/store/builtin-tools/categories")
    async def admin_store_builtin_tool_categories():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        result = await a._to_thread(a._get_service(BuiltinToolService).get_categories)
        return a._ok(result)

    @quart_app.get("/admin/store/builtin-tools/<string:provider_name>/tools/<string:tool_name>")
    async def admin_store_builtin_tool_detail(provider_name, tool_name):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        result = await a._to_thread(
            a._get_service(BuiltinToolService).get_provider_tool,
            provider_name,
            tool_name,
        )
        return a._ok(result)

    # 注：内置工具/技能图标曾在此处另开 admin 副本（/admin/store/*/icon）。
    # 图标是**公共静态资源**（所有 realm 同一份字节，<img> 请求无法携带
    # Authorization 头），admin 副本必然 401 裂图；已收敛到免鉴权的
    # /builtin-tools/<provider>/icon 与 /skills/<id>/icon 单一入口。

    @quart_app.get("/admin/store/skills/categories")
    async def admin_store_skill_categories():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.skill_schema import GetSkillsCategoriesResp
        from internal.service.skill_service import SkillService

        return a._ok(
            GetSkillsCategoriesResp().dump(
                await a._to_thread(a._get_service(SkillService).get_skill_categories)
            )
        )

    @quart_app.get("/admin/store/skills")
    async def admin_store_skills_with_page():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        req = a.SimpleNamespace(
            current_page=a._field(a._int_arg("current_page", 1), 1),
            page_size=a._field(a._int_arg("page_size", 20), 20),
            search_word=a._field(request.args.get("search_word"), None),
            category=a._field(request.args.get("category"), None),
        )
        skills, paginator = await a._to_thread(
            a._get_service(SkillService).get_skill_packages_with_page, req
        )
        resp = SkillPackageResp(many=True)
        return a._ok({"list": resp.dump(skills), "paginator": asdict(paginator)})

    @quart_app.get("/admin/store/skills/<uuid:skill_id>")
    async def admin_store_skill_detail(skill_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        skill_package = await a._to_thread(
            a._get_service(SkillService).get_skill_package, skill_id
        )
        return a._ok(SkillPackageResp().dump(skill_package))

    @quart_app.get("/admin/store/mcp-providers/categories")
    async def admin_store_mcp_categories():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.mcp_schema import GetMcpCategoriesResp

        return a._ok(GetMcpCategoriesResp().dump({}))

    @quart_app.get("/admin/store/mcp-providers")
    async def admin_store_mcp_providers_with_page():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.mcp_schema import McpProviderResp
        from internal.service.mcp_service import McpService

        req = a.SimpleNamespace(
            current_page=a._field(a._int_arg("current_page", 1), 1),
            page_size=a._field(a._int_arg("page_size", 20), 20),
            search_word=a._field(request.args.get("search_word"), None),
            category=a._field(request.args.get("category"), None),
        )
        providers, paginator = await a._to_thread(
            a._get_service(McpService).get_public_mcp_providers_with_page, req, account
        )
        resp = McpProviderResp(many=True)
        return a._ok({"list": resp.dump(providers), "paginator": asdict(paginator)})

    @quart_app.get("/admin/store/mcp-providers/<string:provider_key>")
    async def admin_store_mcp_provider(provider_key):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.mcp_schema import McpProviderResp
        from internal.service.mcp_service import McpService

        provider = await a._to_thread(
            a._get_service(McpService).get_public_mcp_provider, provider_key, account
        )
        return a._ok(McpProviderResp().dump(provider))

    # ------------------------------------------------------------------
    # admin OpenAPI 密钥：让 admin 页面走 admin 凭证，不依赖用户域接口
    # ------------------------------------------------------------------
    @quart_app.get("/admin/openapi/api-keys")
    async def admin_get_api_keys_with_page():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.schema.api_key_schema import GetApiKeysWithPageResp
        from internal.service import ApiKeyService

        req = a.SimpleNamespace(
            current_page=a._field(a._int_arg("current_page", 1), 1),
            page_size=a._field(a._int_arg("page_size", 20), 20),
        )
        api_keys, paginator = await a._to_thread(
            a._get_service(ApiKeyService).get_api_keys_with_page, req, account
        )
        resp = GetApiKeysWithPageResp(many=True)
        return a._ok({"list": resp.dump(api_keys), "paginator": asdict(paginator)})

    @quart_app.post("/admin/openapi/api-keys")
    async def admin_create_api_key():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return a._json_resp(
                code="validate_error",
                message="名称不能为空",
                data={"name": ["名称不能为空"]},
                status=400,
            )
        req = a.SimpleNamespace(
            name=a._field(name),
            description=a._field(str(payload.get("description") or "")),
        )
        created_api_key = await a._to_thread(
            a._get_service(ApiKeyService).create_api_key, req, account
        )
        api_key_value = (
            created_api_key.get("api_key")
            if isinstance(created_api_key, dict)
            else getattr(created_api_key, "api_key", "")
        )
        return a._ok({"api_key": api_key_value})

    @quart_app.post("/admin/openapi/api-keys/<uuid:api_key_id>")
    async def admin_update_api_key(api_key_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        payload = await request.get_json(force=True, silent=True) or {}
        req_data = {}
        if payload.get("name"):
            req_data["name"] = str(payload["name"])
        if payload.get("description"):
            req_data["description"] = str(payload["description"])
        await a._to_thread(
            a._get_service(ApiKeyService).update_api_key, api_key_id, account, **req_data
        )
        return a._ok_msg("更新API密钥成功")

    @quart_app.post("/admin/openapi/api-keys/<uuid:api_key_id>/is-active")
    async def admin_update_api_key_is_active(api_key_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        payload = await request.get_json(force=True, silent=True) or {}
        req_data = {"is_active": bool(payload.get("is_active", True))}
        await a._to_thread(
            a._get_service(ApiKeyService).update_api_key, api_key_id, account, **req_data
        )
        return a._ok_msg("更新API密钥激活状态成功")

    @quart_app.post("/admin/openapi/api-keys/<uuid:api_key_id>/delete")
    async def admin_delete_api_key(api_key_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        await a._to_thread(
            a._get_service(ApiKeyService).delete_api_key, api_key_id, account
        )
        return a._ok_msg("删除API密钥成功")

    # ------------------------------------------------------------------
    # admin 应用详情选择器自包含：语言模型 / 系统知识库
    # ------------------------------------------------------------------
    @quart_app.get("/admin/language-models")
    async def admin_get_language_models():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.language_model_service import LanguageModelService

        result = await a._to_thread(a._get_service(LanguageModelService).get_language_models)
        return a._ok(result)

    @quart_app.get("/admin/language-models/<string:provider_name>/<string:model_name>")
    async def admin_get_language_model(provider_name, model_name):
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.language_model_service import LanguageModelService

        result = await a._to_thread(
            a._get_service(LanguageModelService).get_language_model,
            provider_name,
            model_name,
        )
        return a._ok(result)

    @quart_app.get("/admin/space/system-knowledge-bases")
    async def admin_list_system_knowledge_bases():
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err

        from internal.service.scoped_knowledge_service import UserContentKnowledgeService

        user_content_service = a._get_service(UserContentKnowledgeService)
        bases = await a._to_thread(user_content_service.list_readable_system_bases)
        result = [
            {
                "id": str(base.id),
                "name": base.name,
                "description": base.description or "",
                "knowledge_scope": base.knowledge_scope,
            }
            for base in bases
        ]
        return a._ok({"list": result})

    # ------------------------------------------------------------------
    # admin 邮件发送配置（mail_config 单行 JSONB）：读取 / 更新 / 测试发送
    # ------------------------------------------------------------------
    @quart_app.get("/admin/mail-config")
    async def admin_mail_config_get():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        from internal.service.mail_config_service import MailConfigService

        cfg = await a._to_thread(a._get_service(MailConfigService).get_config)
        return a._ok({"configs": cfg})

    @quart_app.put("/admin/mail-config")
    async def admin_mail_config_put():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        from internal.service.mail_config_service import MailConfigService

        try:
            cfg = await a._to_thread(
                a._get_service(MailConfigService).update_config,
                payload.get("configs") or {},
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={"configs": [str(exc)]}, status=400)
        return a._ok({"configs": cfg})

    @quart_app.post("/admin/mail-config/test")
    async def admin_mail_config_test():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        to = str(payload.get("to") or "").strip()
        from internal.service.mail_config_service import MailConfigService

        try:
            result = await a._to_thread(a._get_service(MailConfigService).send_test, recipient=to)
        except Exception as exc:
            return a._ok({"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin 短信发送配置（sms_config 单行 JSONB）：读取 / 更新 / 测试发送
    # ------------------------------------------------------------------
    @quart_app.get("/admin/sms-config")
    async def admin_sms_config_get():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        from internal.service.sms_service import SmsService

        # 掩码输出：access_key/access_secret 为密文/明文均不出管理接口（与 push-config 对齐）
        cfg = await a._to_thread(a._get_service(SmsService).get_masked_config)
        return a._ok({"configs": cfg})

    @quart_app.put("/admin/sms-config")
    async def admin_sms_config_put():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        from internal.service.sms_service import SmsService

        try:
            cfg = await a._to_thread(
                a._get_service(SmsService).update_config,
                payload.get("configs") or {},
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={"configs": [str(exc)]}, status=400)
        return a._ok({"configs": cfg})

    @quart_app.post("/admin/sms-config/test")
    async def admin_sms_config_test():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        to = str(payload.get("to") or "").strip()
        from internal.service.sms_service import SmsService

        try:
            result = await a._to_thread(a._get_service(SmsService).send_test, recipient=to)
        except Exception as exc:
            return a._ok({"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin 系统推送配置（push_config 单行 JSONB）：读取 / 更新 / 测试推送
    # 主备次序：个推为主、友盟为辅（密钥字段密文存储，读取掩码）
    # ------------------------------------------------------------------
    @quart_app.get("/admin/push-config")
    async def admin_push_config_get():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        from internal.service.push_config_service import PushConfigService

        cfg = await a._to_thread(a._get_service(PushConfigService).get_config)
        return a._ok({"configs": cfg})

    @quart_app.put("/admin/push-config")
    async def admin_push_config_put():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        from internal.service.push_config_service import PushConfigService

        try:
            cfg = await a._to_thread(
                a._get_service(PushConfigService).update_config,
                payload.get("configs") or {},
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={"configs": [str(exc)]}, status=400)
        return a._ok({"configs": cfg})

    @quart_app.post("/admin/push-config/vapid")
    async def admin_push_config_vapid():
        """生成/轮换 Web Push VAPID 密钥。

        轮换会使所有既有浏览器订阅失效（公钥变化），调用方需提示用户重新开启通知。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        from internal.service.push_config_service import PushConfigService

        result = await a._to_thread(
            a._get_service(PushConfigService).ensure_vapid_keys,
            force=bool(payload.get("rotate")),
        )
        return a._ok(result)

    @quart_app.post("/admin/push-config/test")
    async def admin_push_config_test():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        provider = str(payload.get("provider") or "").strip()
        device_token = str(payload.get("device_token") or "").strip()
        from internal.service.push_service import PushGatewayService

        try:
            result = await a._to_thread(
                a._get_service(PushGatewayService).send_test,
                provider=provider,
                device_token=device_token,
            )
        except Exception as exc:
            return a._ok({"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin 桌面客户端连接配置（desktop_client_config 单行 JSONB）：读取 / 更新
    # ------------------------------------------------------------------
    @quart_app.get("/admin/desktop-client-config")
    async def admin_desktop_client_config_get():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        from internal.service.desktop_client_config_service import DesktopClientConfigService

        cfg = await a._to_thread(a._get_service(DesktopClientConfigService).get_config)
        return a._ok({"configs": cfg})

    @quart_app.put("/admin/desktop-client-config")
    async def admin_desktop_client_config_put():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        from internal.service.desktop_client_config_service import DesktopClientConfigService

        try:
            cfg = await a._to_thread(
                a._get_service(DesktopClientConfigService).update_config,
                payload.get("configs") or {},
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={"configs": [str(exc)]}, status=400)
        return a._ok({"configs": cfg})

    @quart_app.post("/admin/desktop-update/check")
    async def admin_desktop_update_check():
        """检查更新包目录下是否有可下发的版本（读 latest.yml 解析）。

        供管理员在开启推送前核对上游版本与更新内容；不修改任何状态。
        """
        from app.http import asgi_app as a
        from internal.service.desktop_client_config_service import DesktopClientConfigService

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        cfg = await a._to_thread(a._get_service(DesktopClientConfigService).get_config)
        feed_url = str(cfg.get("update_feed_url") or "").strip().rstrip("/")
        if not feed_url:
            return a._json_resp(
                code="validate_error",
                message="请先配置更新包地址",
                data={},
                status=400,
            )

        try:
            result = await a._to_thread(_fetch_desktop_update_latest, feed_url)
        except Exception as exc:
            return a._ok({"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin 全局控制配置（global_control_config 单行 JSONB）：读取 / 更新
    # 系统级全局行为配置（模型运行时降级 / 外部素材获取 / 会话级 Checkpoint /
    # 技能目录同步 / 图像请求策略 / 视觉兜底模型 / 路由置信度门控），按 section 分组更新。
    # ------------------------------------------------------------------
    @quart_app.get("/admin/global-control-config")
    async def admin_global_control_config_get():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        configs = await a._to_thread(a._get_service(GlobalControlConfigService).get_all_configs)
        return a._ok({"configs": configs})

    @quart_app.put("/admin/global-control-config")
    async def admin_global_control_config_put():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        section = str(payload.get("section") or "").strip()
        patch = payload.get("configs") or {}
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        try:
            cfg = await a._to_thread(
                a._get_service(GlobalControlConfigService).update_config,
                section,
                patch,
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={"configs": [str(exc)]}, status=400)
        return a._ok({"section": section, "configs": cfg})

    @quart_app.get("/admin/proactive-stats")
    async def async_admin_proactive_stats():
        """P3-13 影子模式全局视图：决策分布 / 影子占比 / 活跃用户。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        from internal.service.proactive_feed_service import ProactiveFeedService

        try:
            days = int(request.args.get("days") or 7)
        except (TypeError, ValueError):
            days = 7
        stats = await a._to_thread(
            a._get_service(ProactiveFeedService).stats, None, days
        )
        return a._ok(stats)

    # ------------------------------------------------------------------
    # 实时语音试听：按当前配置（或指定音色）让 S2S 念一句，返回 WAV base64。
    # 管理员换音色时先听再保存，避免「保存后才发现不合适」。
    # ------------------------------------------------------------------
    @quart_app.post("/admin/global-control-config/voice-preview")
    async def admin_voice_preview():
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("system_config:manage")
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        text = str(payload.get("text") or "你好，我是小钰，很高兴认识你。").strip()[:120]
        requested_speaker = str(payload.get("speaker") or "").strip()

        from internal.service.realtime_voice_service import (
            RealtimeVoiceService,
            S2S_OUTPUT_SAMPLE_RATE,
            _pcm_to_wav_bytes,
        )

        config = await a._to_thread(RealtimeVoiceService.load_realtime_voice_config)
        api_key = str(config.get("api_key") or "")
        if not api_key:
            return a._json_resp(
                code="validate_error",
                message="请先配置语音控制台 API Key",
                status=400,
            )
        speaker = requested_speaker or str(config.get("speaker") or "saturn_zh_female_keainvsheng_tob")

        from internal.service.doubao_realtime_client import DoubaoRealtimeClient
        from internal.service import doubao_realtime_protocol as protocol

        client = DoubaoRealtimeClient(
            api_key,
            resource_id=str(config.get("resource_id") or "volc.speech.dialog"),
            speaker=speaker,
            model_version=str(config.get("model_version") or "2.2.0.0"),
            bot_name=str(config.get("bot_name") or "小钰"),
            system_role=str(config.get("system_role") or ""),
            speaking_style=str(config.get("speaking_style") or ""),
            strict_audit=True,
            input_mod="text",
        )
        audio = bytearray()
        try:
            await client.connect()
            await client.start_session()
            await client.send_text(text)
            import asyncio as _asyncio
            import time as _time

            deadline = _time.monotonic() + 25
            while _time.monotonic() < deadline:
                frame = await client.recv(timeout=5)
                if frame is None:
                    continue
                if frame.get("type") == "closed":
                    break
                if frame.get("event") == protocol.EVENT_TTS_RESPONSE:
                    chunk = frame.get("payload") or b""
                    if isinstance(chunk, (bytes, bytearray)):
                        audio.extend(chunk)
                if frame.get("event") == protocol.EVENT_TTS_ENDED:
                    break
            await _asyncio.sleep(0)
        except Exception as exc:  # noqa: BLE001
            return a._json_resp(
                code="voice_preview_failed",
                message=f"试听失败：{type(exc).__name__}: {str(exc)[:120]}",
                status=502,
            )
        finally:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass

        if not audio:
            return a._json_resp(
                code="voice_preview_empty",
                message="试听没有返回音频，请检查音色 ID 与模型版本是否匹配",
                status=502,
            )

        import base64 as _base64

        wav = _pcm_to_wav_bytes(bytes(audio), S2S_OUTPUT_SAMPLE_RATE, 1, 2)
        return a._ok({
            "speaker": speaker,
            "format": "wav",
            "sample_rate": S2S_OUTPUT_SAMPLE_RATE,
            "audio": _base64.b64encode(wav).decode("ascii"),
        })
