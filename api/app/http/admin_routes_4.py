"""Quart 异步端点迁移：管理员技能包（admin_skills_handler）与管理员 MCP（admin_mcp_handler）。

实现来源：
- internal/handler/admin_skills_handler.py
- internal/handler/admin_mcp_handler.py

路径与 HTTP 方法来源：internal/router/router.py 中 ``self.admin_skills_handler.`` 与
``self.admin_mcp_handler.`` 的注册段。同步 service 调用统一经 asyncio.to_thread 移入线程池。
"""

from quart import request

_registered = False


async def _record_mutation_audit(
    *,
    action: str,
    resource_type: str,
    resource_id: str = "",
    after_data: dict | None = None,
) -> None:
    """记录管理员关键写操作的审计日志（失败不影响主流程）。"""
    try:
        from app.http.admin_routes_6 import _get_operator_context
        from app.http import asgi_app as a
        from internal.service.audit_log_service import AuditLogService

        operator_id, ip, user_agent = await _get_operator_context()
        if not operator_id:
            return
        service = a._get_service(AuditLogService)
        if service is None:
            return
        await a._to_thread(
            service.record,
            admin_user_id=operator_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            ip=ip,
            user_agent=user_agent,
            after_data=after_data or {},
        )
    except Exception:
        from app.http import asgi_app as a

        a.logger.warning("记录管理员审计日志失败: action=%s", action, exc_info=True)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    # ------------------------------------------------------------------ #
    #  管理员技能包模块（admin_skills_handler）                              #
    # ------------------------------------------------------------------ #

    @quart_app.get("/admin/skills/<uuid:skill_id>")
    async def admin_get_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        skill_package = await a._to_thread(a._get_service(SkillService).get_skill_package, skill_id)
        return a._ok(SkillPackageResp().dump(skill_package))

    @quart_app.get("/admin/skills/<uuid:skill_id>/versions")
    async def admin_get_skill_package_versions(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.skill_schema import SkillVersionResp
        from internal.service.skill_service import SkillService

        versions = await a._to_thread(a._get_service(SkillService).get_skill_package_versions, skill_id)
        return a._ok({"list": SkillVersionResp(many=True).dump(versions)})

    @quart_app.post("/admin/skills/<uuid:skill_id>/enable")
    async def admin_enable_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_service import SkillService

        await a._to_thread(a._get_service(SkillService).enable_skill_package, skill_id)
        await _record_mutation_audit(
            action="skill.enable",
            resource_type="skill",
            resource_id=str(skill_id),
        )
        return a._ok_msg("启用技能包成功")

    @quart_app.post("/admin/skills/<uuid:skill_id>/disable")
    async def admin_disable_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_service import SkillService

        await a._to_thread(a._get_service(SkillService).disable_skill_package, skill_id)
        await _record_mutation_audit(
            action="skill.disable",
            resource_type="skill",
            resource_id=str(skill_id),
        )
        return a._ok_msg("停用技能包成功")

    @quart_app.post("/admin/skills/<uuid:skill_id>/sync")
    async def admin_sync_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_service import SkillService

        result = await a._to_thread(a._get_service(SkillService).sync_skill_package, skill_id)
        await _record_mutation_audit(
            action="skill.sync",
            resource_type="skill",
            resource_id=str(skill_id),
        )
        # 回传真实同步结果：调用方据此如实提示（synced / not_configured / skipped / failed），
        # 避免"接口成功"被误解为"已同步到远端"。
        return a._json_resp(
            {
                "sync_status": (result or {}).get("sync_status", ""),
                "sync_error": (result or {}).get("sync_error", ""),
            },
            message="同步技能包成功",
        )

    @quart_app.post("/admin/skills/<uuid:skill_id>/rollback")
    async def admin_rollback_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_service import SkillService

        data = await request.get_json(force=True, silent=True) or {}
        raw_version = data.get("version")
        if raw_version is None or str(raw_version).strip() == "":
            return a._json_resp(
                code="validate_error",
                message="技能版本不能为空",
                data={"version": ["技能版本不能为空"]},
                status=400,
            )
        try:
            version = int(raw_version)
        except (TypeError, ValueError):
            return a._json_resp(
                code="validate_error",
                message="技能版本必须大于0",
                data={"version": ["技能版本必须大于0"]},
                status=400,
            )
        await a._to_thread(a._get_service(SkillService).rollback_skill_package, skill_id, version)
        return a._ok_msg("回滚技能包成功")

    @quart_app.post("/admin/skills")
    async def admin_create_skill_package():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        data = await request.get_json(force=True, silent=True) or {}
        source_key = str(data.get("source_key") or "").strip()
        if not source_key:
            return a._json_resp(
                code="validate_error",
                message="source_key 不能为空",
                data={"source_key": ["source_key 不能为空"]},
                status=400,
            )
        req = a.SimpleNamespace(
            source_key=a._field(source_key),
            name=a._field(data.get("name"), None),
            label=a._field(data.get("label"), None),
            description=a._field(data.get("description"), None),
            category=a._field(data.get("category"), None),
            icon=a._field(data.get("icon"), None),
            executor_type=a._field(data.get("executor_type"), "prompt"),
            enabled=a._field(data.get("enabled"), True),
            readme=a._field(data.get("readme"), None),
            skill_code=a._field(data.get("skill_code"), None),
            capabilities=a._field(data.get("capabilities"), None),
            task_keywords=a._field(data.get("task_keywords"), None),
        )
        payload = {
            "source_key": req.source_key.data,
            "name": req.name.data,
            "label": req.label.data,
            "description": req.description.data,
            "category": req.category.data,
            "icon": req.icon.data,
            "executor_type": req.executor_type.data,
            "enabled": req.enabled.data if req.enabled.data is not None else True,
            "readme": req.readme.data,
            "skill_code": req.skill_code.data,
            "tools": data.get("tools") or [],
            "tags": data.get("tags") or [],
            "capabilities": req.capabilities.data if req.capabilities.data is not None else (data.get("capabilities") or {}),
            "task_keywords": req.task_keywords.data if req.task_keywords.data is not None else [],
        }
        skill_package = await a._to_thread(a._get_service(SkillService).create_skill_package_for_admin, payload)
        return a._ok(SkillPackageResp().dump(skill_package))

    @quart_app.post("/admin/skills/<uuid:skill_id>")
    async def admin_update_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        data = await request.get_json(force=True, silent=True) or {}
        req = a.SimpleNamespace(
            name=a._field(data.get("name"), None),
            label=a._field(data.get("label"), None),
            description=a._field(data.get("description"), None),
            category=a._field(data.get("category"), None),
            icon=a._field(data.get("icon"), None),
            executor_type=a._field(data.get("executor_type"), None),
            enabled=a._field(data.get("enabled"), None),
            readme=a._field(data.get("readme"), None),
            skill_code=a._field(data.get("skill_code"), None),
            capabilities=a._field(data.get("capabilities"), None),
            task_keywords=a._field(data.get("task_keywords"), None),
        )
        payload = {
            "name": req.name.data,
            "label": req.label.data,
            "description": req.description.data,
            "category": req.category.data,
            "icon": req.icon.data,
            "executor_type": req.executor_type.data,
            "enabled": req.enabled.data,
            "readme": req.readme.data,
            "skill_code": req.skill_code.data,
            "tools": data.get("tools") or [],
            "tags": data.get("tags") or [],
            "capabilities": req.capabilities.data if req.capabilities.data is not None else (data.get("capabilities") or {}),
            "task_keywords": req.task_keywords.data if req.task_keywords.data is not None else None,
        }
        skill_package = await a._to_thread(a._get_service(SkillService).update_skill_package_for_admin, skill_id, payload)
        return a._ok(SkillPackageResp().dump(skill_package))

    @quart_app.post("/admin/skills/<uuid:skill_id>/delete")
    async def admin_delete_skill_package(skill_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_service import SkillService

        data = await request.get_json(force=True, silent=True) or {}
        retention_days = data.get("retention_days")
        await a._to_thread(
            a._get_service(SkillService).delete_skill_package_for_admin,
            skill_id,
            retention_days=retention_days,
            deleted_by=None,
        )
        return a._ok_msg("删除技能包成功")

    @quart_app.get("/admin/skills/catalog-packages")
    async def admin_list_catalog_packages():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.skill_schema import CatalogPackageResp
        from internal.service.skill_service import SkillService

        packages = await a._to_thread(a._get_service(SkillService).list_catalog_packages_for_admin)
        return a._ok({"list": CatalogPackageResp(many=True).dump(packages)})

    @quart_app.post("/admin/skills/import-catalog")
    async def admin_import_catalog_package():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        data = await request.get_json(force=True, silent=True) or {}
        source_key = str(data.get("source_key") or "").strip()
        if not source_key:
            return a._json_resp(
                code="validate_error",
                message="source_key 不能为空",
                data={"source_key": ["source_key 不能为空"]},
                status=400,
            )
        skill_package = await a._to_thread(a._get_service(SkillService).import_catalog_package_for_admin, source_key)
        return a._ok(SkillPackageResp().dump(skill_package))

    @quart_app.post("/admin/skills/import-zip")
    async def admin_import_skill_zip():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_import_service import SkillImportService

        files = await request.files
        file = files.get("file")
        if file is None or not getattr(file, "filename", ""):
            return a._json_resp(
                code="validate_error",
                message="请选择要上传的 zip 文件",
                data={"file": ["请选择要上传的 zip 文件"]},
                status=400,
            )
        form = await request.form or {}
        overwrite = str(form.get("overwrite") or "").lower() in ("true", "1", "yes")
        try:
            file_bytes = file.read()
        except Exception as exc:
            return a._json_resp(
                code="validate_error",
                message=f"读取上传文件失败: {exc}",
                data={"file": [f"读取上传文件失败: {exc}"]},
                status=400,
            )
        result = await a._to_thread(a._get_service(SkillImportService).import_from_zip, file_bytes, overwrite=overwrite)
        return a._ok(result)

    @quart_app.post("/admin/skills/import-github")
    async def admin_import_skill_github():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_import_service import SkillImportService

        data = await request.get_json(force=True, silent=True) or {}
        github_url = str(data.get("github_url") or "").strip()
        if not github_url:
            return a._json_resp(
                code="validate_error",
                message="github_url 不能为空",
                data={"github_url": ["github_url 不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(SkillImportService).import_from_github_url,
            github_url,
            overwrite=bool(data.get("overwrite", False)),
        )
        return a._ok(result)

    @quart_app.post("/admin/skills/import-json")
    async def admin_import_skill_json():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.skill_import_service import SkillImportService

        data = await request.get_json(force=True, silent=True) or {}
        config_json = str(data.get("config_json") or "")
        if not config_json:
            return a._json_resp(
                code="validate_error",
                message="config_json 不能为空",
                data={"config_json": ["config_json 不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(SkillImportService).import_from_json,
            config_json,
            overwrite=bool(data.get("overwrite", False)),
        )
        return a._ok(result)

    # ------------------------------------------------------------------ #
    #  管理员 MCP 模块（admin_mcp_handler）                                 #
    # ------------------------------------------------------------------ #

    @quart_app.get("/admin/mcp/categories")
    async def admin_get_mcp_categories():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        categories = await a._to_thread(a._get_service(McpService).get_mcp_categories)
        return a._ok({"categories": categories})

    @quart_app.post("/admin/mcp/import-mcp-json")
    async def admin_import_mcp_json():
        from app.http import asgi_app as a
        # 导入即创建资源，同样需要管理员绑定账号作为归属（见 create 路由说明）
        account, err = await a._resolve_admin_account()
        if err is not None:
            return err
        from internal.service.mcp_import_service import McpImportService

        data = await request.get_json(force=True, silent=True) or {}
        config_json = str(data.get("config_json") or "")
        if not config_json:
            return a._json_resp(
                code="validate_error",
                message="config_json 不能为空",
                data={"config_json": ["config_json 不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(McpImportService).import_from_mcp_json,
            config_json,
            account_id=account.id,
            overwrite=bool(data.get("overwrite", False)),
        )
        await _record_mutation_audit(
            action="mcp.import_mcp_json",
            resource_type="mcp",
            after_data={"count": len(result) if isinstance(result, list) else 0},
        )
        return a._ok(result)

    @quart_app.post("/admin/mcp/preview-url")
    async def admin_preview_mcp_url():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_import_service import McpImportService

        data = await request.get_json(force=True, silent=True) or {}
        url = str(data.get("url") or "").strip()
        if not url:
            return a._json_resp(
                code="validate_error",
                message="url 不能为空",
                data={"url": ["url 不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(McpImportService).preview_tools_from_url,
            url,
            headers=data.get("headers") or [],
            transport=str(data.get("transport") or "http"),
        )
        return a._ok(result)

    @quart_app.post("/admin/mcp/resolve-source")
    async def admin_resolve_mcp_source():
        """开源探测：判断一个 MCP 应「本地收录」还是「远端直连」。

        入参 ``{spec} | {identifier} | {name} | {url}``；只读探测，不落库。
        决策逻辑在 ``McpSourceResolver``（单一权威），admin 与工具自动进化共用。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_source_resolver import McpSourceResolver

        data = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(McpSourceResolver().resolve, data)
        return a._ok(result)

    @quart_app.post("/admin/mcp/import-url")
    async def admin_import_mcp_url():
        from app.http import asgi_app as a
        # 导入即创建资源，同样需要管理员绑定账号作为归属（见 create 路由说明）
        account, err = await a._resolve_admin_account()
        if err is not None:
            return err
        from internal.service.mcp_import_service import McpImportService

        data = await request.get_json(force=True, silent=True) or {}
        url = str(data.get("url") or "").strip()
        name = str(data.get("name") or "").strip()
        if not url:
            return a._json_resp(
                code="validate_error",
                message="url 不能为空",
                data={"url": ["url 不能为空"]},
                status=400,
            )
        if not name:
            return a._json_resp(
                code="validate_error",
                message="MCP 名称不能为空",
                data={"name": ["MCP 名称不能为空"]},
                status=400,
            )
        provider = await a._to_thread(
            a._get_service(McpImportService).import_from_url,
            url,
            name,
            str(data.get("description") or ""),
            data.get("headers") or [],
            account_id=account.id,
            transport=str(data.get("transport") or "http"),
            category=str(data.get("category") or "other"),
            icon=str(data.get("icon") or ""),
        )
        await _record_mutation_audit(
            action="mcp.import_url",
            resource_type="mcp",
            resource_id=str(provider.id),
            after_data={"name": name, "url": url},
        )
        return a._ok({"id": str(provider.id)})

    @quart_app.post("/admin/mcp/import-json")
    async def admin_import_mcp_json_config():
        from app.http import asgi_app as a
        # 导入即创建资源，同样需要管理员绑定账号作为归属（见 create 路由说明）
        account, err = await a._resolve_admin_account()
        if err is not None:
            return err
        from internal.service.mcp_import_service import McpImportService

        data = await request.get_json(force=True, silent=True) or {}
        config_json = str(data.get("config_json") or "")
        if not config_json:
            return a._json_resp(
                code="validate_error",
                message="config_json 不能为空",
                data={"config_json": ["config_json 不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(McpImportService).import_from_json,
            config_json,
            account.id,
            overwrite=bool(data.get("overwrite", False)),
        )
        await _record_mutation_audit(
            action="mcp.import_json",
            resource_type="mcp",
            after_data={"count": len(result) if isinstance(result, list) else 0},
        )
        return a._ok(result)

    @quart_app.post("/admin/mcp")
    async def admin_create_mcp_provider():
        from app.http import asgi_app as a
        # 创建资源需要落库归属账号：取管理员绑定的用户端账号（与用户端账号解耦，见 support 说明）
        account, err = await a._resolve_admin_account()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        data = await request.get_json(force=True, silent=True) or {}
        name = str(data.get("name") or "").strip()
        description = str(data.get("description") or "").strip()
        if not name:
            return a._json_resp(
                code="validate_error",
                message="MCP 名称不能为空",
                data={"name": ["MCP 名称不能为空"]},
                status=400,
            )
        if not description:
            return a._json_resp(
                code="validate_error",
                message="MCP 描述不能为空",
                data={"description": ["MCP 描述不能为空"]},
                status=400,
            )
        req = a.SimpleNamespace(
            name=a._field(name),
            label=a._field(data.get("label"), ""),
            icon=a._field(data.get("icon"), ""),
            description=a._field(description),
            category=a._field(data.get("category"), "other"),
            transport=a._field(data.get("transport"), "streamable_http"),
            url=a._field(data.get("url"), ""),
            command=a._field(data.get("command"), ""),
            headers=a._field(data.get("headers") or []),
            tool_names=a._field(data.get("tool_names") or []),
            args=a._field(data.get("args") or []),
            env=a._field(data.get("env") or {}),
            tool_schema=a._field(data.get("tool_schema") or {}),
            timeout_seconds=a._field(data.get("timeout_seconds"), 30),
            task_keywords=a._field(data.get("task_keywords") or []),
        )
        provider = await a._to_thread(a._get_service(McpService).create_mcp_provider, req, account)
        await _record_mutation_audit(
            action="mcp.create",
            resource_type="mcp",
            resource_id=str(provider.id),
            after_data={"name": name, "transport": req.transport.data},
        )
        return a._ok({"id": str(provider.id)})

    @quart_app.get("/admin/mcp/<uuid:provider_id>")
    async def admin_get_mcp_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.mcp_schema import McpProviderResp
        from internal.service.mcp_service import McpService

        provider = await a._to_thread(a._get_service(McpService).get_mcp_provider_for_admin, provider_id)
        return a._ok(McpProviderResp().dump(provider))

    @quart_app.patch("/admin/mcp/<uuid:provider_id>")
    async def admin_update_mcp_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        data = await request.get_json(force=True, silent=True) or {}
        name = str(data.get("name") or "").strip()
        description = str(data.get("description") or "").strip()
        if not name:
            return a._json_resp(
                code="validate_error",
                message="MCP 名称不能为空",
                data={"name": ["MCP 名称不能为空"]},
                status=400,
            )
        if not description:
            return a._json_resp(
                code="validate_error",
                message="MCP 描述不能为空",
                data={"description": ["MCP 描述不能为空"]},
                status=400,
            )
        req = a.SimpleNamespace(
            name=a._field(name),
            label=a._field(data.get("label"), ""),
            icon=a._field(data.get("icon"), ""),
            description=a._field(description),
            category=a._field(data.get("category"), "other"),
            transport=a._field(data.get("transport"), "streamable_http"),
            url=a._field(data.get("url"), ""),
            command=a._field(data.get("command"), ""),
            headers=a._field(data.get("headers") or []),
            tool_names=a._field(data.get("tool_names") or []),
            args=a._field(data.get("args") or []),
            env=a._field(data.get("env") or {}),
            tool_schema=a._field(data.get("tool_schema") or {}),
            timeout_seconds=a._field(data.get("timeout_seconds"), 30),
            task_keywords=a._field(data.get("task_keywords") or []),
        )
        await a._to_thread(a._get_service(McpService).update_mcp_provider_for_admin, provider_id, req)
        await _record_mutation_audit(
            action="mcp.update",
            resource_type="mcp",
            resource_id=str(provider_id),
            after_data={"name": name},
        )
        return a._ok_msg("更新MCP成功")

    @quart_app.post("/admin/mcp/<uuid:provider_id>/sync")
    async def admin_sync_mcp_provider(provider_id):
        """手动同步 MCP 工具，并回传真实同步结果（失败不再被吞，体检 P0-5）。"""
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        result = await a._to_thread(a._get_service(McpService).sync_mcp_tools, provider_id)
        await _record_mutation_audit(
            action="mcp.sync",
            resource_type="mcp",
            resource_id=str(provider_id),
        )
        return a._json_resp(
            {
                "sync_status": (result or {}).get("status", ""),
                "sync_error": (result or {}).get("error", ""),
                "synced": (result or {}).get("synced", 0),
            },
            message="同步 MCP 工具完成",
        )

    @quart_app.post("/admin/mcp/<uuid:provider_id>/probe")
    async def admin_probe_mcp_provider(provider_id):
        """测试 MCP 连通性：返回是否可达、工具数量与失败原因（不写库）。"""
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        result = await a._to_thread(a._get_service(McpService).probe_mcp_provider, provider_id)
        return a._ok(result)

    @quart_app.post("/admin/mcp/<uuid:provider_id>/regenerate-icon")
    async def admin_regenerate_mcp_icon(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        icon = await a._to_thread(a._get_service(McpService).regenerate_icon_for_admin, provider_id)
        return a._ok({"icon": icon})

    @quart_app.post("/admin/mcp/generate-icon-preview")
    async def admin_mcp_generate_icon_preview():
        """生成 MCP 图标预览（不落库）——admin 配置面专用（用户侧写端点已移除 2026-10-11）。"""
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return a._json_resp(
                code="validate_error",
                message="MCP 名称不能为空",
                data={"name": ["MCP 名称不能为空"]},
                status=400,
            )
        icon = await a._to_thread(
            a._get_service(McpService).generate_icon_preview,
            name,
            str(payload.get("description") or ""),
        )
        return a._ok({"icon": icon})

    @quart_app.post("/admin/mcp/<uuid:provider_id>/publish")
    async def admin_publish_mcp_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        await a._to_thread(a._get_service(McpService).publish_mcp_provider_for_admin, provider_id)
        await _record_mutation_audit(
            action="mcp.publish",
            resource_type="mcp",
            resource_id=str(provider_id),
        )
        return a._ok_msg("发布MCP成功")

    @quart_app.post("/admin/mcp/<uuid:provider_id>/unpublish")
    async def admin_unpublish_mcp_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        await a._to_thread(a._get_service(McpService).unpublish_mcp_provider_for_admin, provider_id)
        await _record_mutation_audit(
            action="mcp.unpublish",
            resource_type="mcp",
            resource_id=str(provider_id),
        )
        return a._ok_msg("取消发布MCP成功")

    @quart_app.delete("/admin/mcp/<uuid:provider_id>")
    async def admin_delete_mcp_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.mcp_service import McpService

        data = await request.get_json(force=True, silent=True) or {}
        retention_days = data.get("retention_days")
        await a._to_thread(
            a._get_service(McpService).delete_mcp_provider_for_admin,
            provider_id,
            retention_days=retention_days,
            deleted_by=None,
        )
        await _record_mutation_audit(
            action="mcp.delete",
            resource_type="mcp",
            resource_id=str(provider_id),
        )
        return a._ok_msg("删除MCP成功")

    # ---------------------------------------------------------------------- #
    # CLI 工具来源（source_type=cli）：与 builtin/api_tool/mcp/skill 并列
    # ---------------------------------------------------------------------- #

    @quart_app.get("/admin/cli")
    async def admin_list_cli_providers():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.cli_service import CliService

        items = await a._to_thread(a._get_service(CliService).list_providers, account.id)
        return a._ok({"items": items})

    @quart_app.post("/admin/cli")
    async def admin_create_cli_provider():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.cli_service import CliService

        data = await request.get_json(force=True, silent=True) or {}
        name = str(data.get("name") or "").strip()
        command = str(data.get("command") or "").strip()
        tool_schema = data.get("tool_schema") or {}
        if not name:
            return a._json_resp(
                code="validate_error",
                message="CLI 名称不能为空",
                data={"name": ["CLI 名称不能为空"]},
                status=400,
            )
        if not command:
            return a._json_resp(
                code="validate_error",
                message="CLI 命令不能为空",
                data={"command": ["CLI 命令不能为空"]},
                status=400,
            )
        # 纯 CLI 无自描述能力：不声明能力说明书即不可用（服务端与前端均校验）
        if not isinstance(tool_schema, dict) or not tool_schema:
            return a._json_resp(
                code="validate_error",
                message="CLI 能力说明书不能为空",
                data={"tool_schema": ["请至少声明一个工具及其描述"]},
                status=400,
            )

        # admin 创建的是**平台级公共 provider**：account_id 置 None、is_public=True。
        # 表外键 cli_provider.account_id → account（普通用户表），管理员 id 不在其中——
        # 传 account.id 会 FK 违规（这正是 cli_provider 长期为空的根因）；
        # 且只有 is_public=True 才能被用户端助手的工具候选池收集（见 ToolInventoryService._collect_cli_tools）。
        provider = await a._to_thread(
            a._get_service(CliService).create_provider,
            account_id=None,
            name=name,
            label=str(data.get("label") or ""),
            description=str(data.get("description") or ""),
            category=str(data.get("category") or "other"),
            command=command,
            args=list(data.get("args") or []),
            env=dict(data.get("env") or {}),
            tool_schema=dict(tool_schema),
            task_keywords=list(data.get("task_keywords") or []),
            timeout_seconds=int(data.get("timeout_seconds") or 30),
            enabled=bool(data.get("enabled", True)),
            is_public=True,
        )
        await _record_mutation_audit(
            action="cli.create",
            resource_type="cli",
            resource_id=str(provider.id),
            after_data={"name": name, "command": command},
        )
        return a._ok({"id": str(provider.id)})

    @quart_app.post("/admin/cli/test-run")
    async def admin_cli_test_run():
        """试运行：用未保存的配置执行一次 raw 通道，返回最终命令与输出。

        与线上执行走同一个 `CliService.test_run`（内部复用 McpStdioClient），
        管理员在保存前就能确认「命令 + 占位符 + 说明书」是否配通。
        """
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.exception import FailException
        from internal.service.cli_service import CliService

        data = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(
                a._get_service(CliService).test_run,
                command=str(data.get("command") or ""),
                args=list(data.get("args") or []),
                tool_schema=data.get("tool_schema") or {},
                tool_name=str(data.get("tool_name") or ""),
                arguments=dict(data.get("arguments") or {}),
                env=dict(data.get("env") or {}),
                timeout_seconds=int(data.get("timeout_seconds") or 30),
            )
        except FailException as exc:
            return a._json_resp(
                code="validate_error", message=str(exc), data=None, status=400
            )
        return a._ok(result)

    @quart_app.get("/admin/cli/<uuid:provider_id>")
    async def admin_get_cli_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.cli_service import CliService

        provider = await a._to_thread(a._get_service(CliService).get_provider, provider_id)
        if provider is None:
            return a._json_resp(code="not_found", message="CLI 不存在", status=404)
        return a._ok(await a._to_thread(a._get_service(CliService).to_dict, provider))

    @quart_app.put("/admin/cli/<uuid:provider_id>")
    async def admin_update_cli_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.cli_service import CliService

        data = await request.get_json(force=True, silent=True) or {}
        fields = {
            key: data[key]
            for key in (
                "label", "description", "category", "command", "args",
                "env", "tool_schema", "task_keywords", "timeout_seconds", "enabled",
            )
            if key in data
        }
        if "tool_schema" in fields and not fields["tool_schema"]:
            return a._json_resp(
                code="validate_error",
                message="CLI 能力说明书不能为空",
                data={"tool_schema": ["请至少声明一个工具及其描述"]},
                status=400,
            )
        provider = await a._to_thread(
            a._get_service(CliService).update_provider, provider_id, **fields
        )
        if provider is None:
            return a._json_resp(code="not_found", message="CLI 不存在", status=404)
        await _record_mutation_audit(
            action="cli.update",
            resource_type="cli",
            resource_id=str(provider_id),
            after_data={"fields": sorted(fields.keys())},
        )
        return a._ok_msg("更新CLI成功")

    @quart_app.delete("/admin/cli/<uuid:provider_id>")
    async def admin_delete_cli_provider(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.cli_service import CliService

        deleted = await a._to_thread(a._get_service(CliService).delete_provider, provider_id)
        if not deleted:
            return a._json_resp(code="not_found", message="CLI 不存在", status=404)
        await _record_mutation_audit(
            action="cli.delete",
            resource_type="cli",
            resource_id=str(provider_id),
        )
        return a._ok_msg("删除CLI成功")
