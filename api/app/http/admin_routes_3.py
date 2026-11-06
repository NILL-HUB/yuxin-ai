from quart import request

_registered = False


def _int_arg(name, default):
    raw = request.args.get(name)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


async def _to_thread_or_validate(fn, *args, **kwargs):
    """执行写操作，并把字段级校验失败映射为 HTTP 400。

    全局 CustomException 处理器对 VALIDATE_ERROR 只设置业务码、HTTP 仍为 200；
    写入接口的契约要求「400 + 字段级 data」，因此在管理端写路由统一在此转换，
    避免每个路由各写一套 try/except。
    """
    from app.http import asgi_app as a
    from internal.exception import ValidateErrorException

    try:
        return await a._to_thread(fn, *args, **kwargs), None
    except ValidateErrorException as exc:
        return None, a._json_resp(
            code="validate_error",
            message=str(exc),
            data=exc.data,
            status=400,
        )


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/admin/model-providers")
    async def admin_model_provider_list():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_provider_schema import AdminModelProviderPageResp
        from internal.service.admin_model_provider_service import AdminModelProviderService

        req = a.SimpleNamespace(
            search=a._field(request.args.get("search") or "", ""),
            status=a._field(request.args.get("status") or "", ""),
            current_page=a._field(_int_arg("current_page", 1), 1),
            page_size=a._field(_int_arg("page_size", 20), 20),
        )
        result = await a._to_thread(
            a._get_service(AdminModelProviderService).list_providers,
            search=req.search.data,
            status=req.status.data,
            current_page=req.current_page.data,
            page_size=req.page_size.data,
        )
        resp = AdminModelProviderPageResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/model-providers/options")
    async def admin_model_provider_options():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_provider_schema import AdminModelProviderOptionsResp
        from internal.service.admin_model_provider_service import AdminModelProviderService

        result = await a._to_thread(
            a._get_service(AdminModelProviderService).list_provider_options
        )
        resp = AdminModelProviderOptionsResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/model-providers")
    async def admin_model_provider_create():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_provider_schema import AdminModelProviderResp
        from internal.service.admin_model_provider_service import AdminModelProviderService

        payload = await request.get_json(force=True, silent=True) or {}
        errors = {}
        if not payload.get("name"):
            errors["name"] = ["name不能为空"]
        if not payload.get("label"):
            errors["label"] = ["label不能为空"]
        if not payload.get("default_base_url"):
            errors["default_base_url"] = ["default_base_url不能为空"]
        if errors:
            first_msg = next(iter(errors.values()))[0]
            return a._json_resp(
                code="validate_error", message=first_msg, data=errors, status=400
            )
        payload.setdefault("description", "")
        payload.setdefault("icon", "")
        payload.setdefault("background", "#FFFFFF")
        payload.setdefault("is_full_url", False)
        payload.setdefault("supported_model_types", ["chat"])
        payload.setdefault("status", "active")
        result = await a._to_thread(
            a._get_service(AdminModelProviderService).create_provider, payload
        )
        resp = AdminModelProviderResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/model-providers/<uuid:provider_id>")
    async def admin_model_provider_get(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_provider_schema import AdminModelProviderResp
        from internal.service.admin_model_provider_service import AdminModelProviderService

        result = await a._to_thread(
            a._get_service(AdminModelProviderService).get_provider, provider_id
        )
        resp = AdminModelProviderResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/model-providers/<uuid:provider_id>")
    async def admin_model_provider_update(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_provider_schema import AdminModelProviderResp
        from internal.service.admin_model_provider_service import AdminModelProviderService

        payload = await request.get_json(force=True, silent=True) or {}
        allowed_fields = [
            "label",
            "description",
            "icon",
            "background",
            "default_base_url",
            "is_full_url",
            "supported_model_types",
            "status",
        ]
        update_data = {k: v for k, v in payload.items() if k in allowed_fields}
        if not update_data:
            return a._json_resp(
                code="validate_error",
                message="No valid fields to update.",
                data={"_": ["No valid fields to update."]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(AdminModelProviderService).update_provider,
            provider_id,
            update_data,
        )
        resp = AdminModelProviderResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/model-providers/<uuid:provider_id>")
    async def admin_model_provider_delete(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_model_provider_service import AdminModelProviderService

        await a._to_thread(
            a._get_service(AdminModelProviderService).delete_provider, provider_id
        )
        return a._ok_msg("删除成功")

    @quart_app.post("/admin/model-providers/<uuid:provider_id>/status")
    async def admin_model_provider_status(provider_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_provider_schema import AdminModelProviderResp
        from internal.service.admin_model_provider_service import AdminModelProviderService

        payload = await request.get_json(force=True, silent=True) or {}
        status = payload.get("status")
        if not status:
            return a._json_resp(
                code="validate_error",
                message="status不能为空",
                data={"status": ["status不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(AdminModelProviderService).set_provider_status,
            provider_id,
            status,
        )
        resp = AdminModelProviderResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/models")
    async def admin_model_pool_list():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelPageResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        req = a.SimpleNamespace(
            search=a._field(request.args.get("search") or "", ""),
            provider=a._field(request.args.get("provider") or "", ""),
            tier=a._field(request.args.get("tier") or "", ""),
            status=a._field(request.args.get("status") or "", ""),
            model_type=a._field(request.args.get("model_type") or "", ""),
            exclude_model_type=a._field(request.args.get("exclude_model_type") or "", ""),
            current_page=a._field(_int_arg("current_page", 1), 1),
            page_size=a._field(_int_arg("page_size", 20), 20),
        )
        result = await a._to_thread(
            a._get_service(AdminModelPoolService).list_models,
            search=req.search.data,
            provider=req.provider.data,
            tier=req.tier.data,
            status=req.status.data,
            model_type=req.model_type.data,
            exclude_model_type=req.exclude_model_type.data,
            current_page=req.current_page.data,
            page_size=req.page_size.data,
        )
        resp = AdminModelPageResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/models")
    async def admin_model_pool_create():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result, error_resp = await _to_thread_or_validate(
            a._get_service(AdminModelPoolService).create_model, payload
        )
        if error_resp is not None:
            return error_resp
        resp = AdminModelResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/models/<uuid:model_id>")
    async def admin_model_pool_get(model_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        result = await a._to_thread(
            a._get_service(AdminModelPoolService).get_model, model_id
        )
        resp = AdminModelResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/models/<uuid:model_id>")
    async def admin_model_pool_update(model_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result, error_resp = await _to_thread_or_validate(
            a._get_service(AdminModelPoolService).update_model, model_id, payload
        )
        if error_resp is not None:
            return error_resp
        resp = AdminModelResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/models/<uuid:model_id>")
    async def admin_model_pool_delete(model_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_model_pool_service import AdminModelPoolService

        await a._to_thread(
            a._get_service(AdminModelPoolService).delete_model, model_id
        )
        return a._ok_msg("删除模型配置成功")

    @quart_app.post("/admin/models/<uuid:model_id>/status")
    async def admin_model_pool_status(model_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        status = payload.get("status")
        if not status:
            return a._json_resp(
                code="validate_error",
                message="status不能为空",
                data={"status": ["status不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(AdminModelPoolService).set_model_status, model_id, status
        )
        resp = AdminModelResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/model-pools/pricing-suggest")
    async def admin_model_pool_pricing_suggest():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from decimal import Decimal

        from internal.core.billing.pricing_guard import build_pricing_preview
        from internal.extension.database_extension import db

        payload = await request.get_json(force=True, silent=True) or {}
        fields = payload.get("fields")
        if not isinstance(fields, dict):
            return a._json_resp(
                code="validate_error",
                message="fields 必填且须为对象",
                data={"fields": ["fields 必填且须为对象"]},
                status=400,
            )
        try:
            margin_ratio = Decimal(str(payload.get("margin_ratio", 0.3)))
        except Exception:
            margin_ratio = Decimal("0.3")

        def _config_value(code: str, default: str) -> Decimal:
            try:
                from internal.model.billing import BillingConfig
                row = (
                    db.session.query(BillingConfig)
                    .filter(BillingConfig.code == code)
                    .one_or_none()
                )
                if row is not None and row.value_numeric:
                    return Decimal(str(row.value_numeric))
            except Exception:
                pass
            return Decimal(default)

        min_margin_ratio = _config_value("min_margin_ratio", "0.1")
        official_price_cap_ratio = _config_value("official_price_cap_ratio", "1.1")

        peak_valley_enabled = str(fields.get("peak_valley_enabled") or "").lower() in (
            "true", "1", "yes", "on",
        )
        cache_pricing_enabled = str(fields.get("cache_pricing_enabled") or "").lower() in (
            "true", "1", "yes", "on",
        )
        # 请求体可选携带官方价（dict：键为 input/output/input_cached 或 peak_input/...）
        official = payload.get("official")
        if not isinstance(official, dict):
            official = None
        preview = build_pricing_preview(
            fields,
            margin_ratio=margin_ratio,
            peak_valley_enabled=peak_valley_enabled,
            cache_pricing_enabled=cache_pricing_enabled,
            official=official,
            official_price_cap_ratio=official_price_cap_ratio,
            min_margin_ratio=min_margin_ratio,
        )
        data = {
            "suggestions": preview["suggestions"],
            "applied": preview["applied"],
            "warnings": preview["warnings"],
        }
        return a._ok(data)

    @quart_app.get("/admin/model-keys")
    async def admin_model_key_list():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelKeyPageResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        req = a.SimpleNamespace(
            provider=a._field(request.args.get("provider") or "", ""),
            status=a._field(request.args.get("status") or "", ""),
            resource_kind=a._field(request.args.get("resource_kind") or "", ""),
            exclude_resource_kind=a._field(request.args.get("exclude_resource_kind") or "", ""),
            current_page=a._field(_int_arg("current_page", 1), 1),
            page_size=a._field(_int_arg("page_size", 20), 20),
        )
        result = await a._to_thread(
            a._get_service(AdminModelPoolService).list_keys,
            provider=req.provider.data,
            status=req.status.data,
            resource_kind=req.resource_kind.data,
            exclude_resource_kind=req.exclude_resource_kind.data,
            current_page=req.current_page.data,
            page_size=req.page_size.data,
        )
        resp = AdminModelKeyPageResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/model-keys")
    async def admin_model_key_create():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelKeyResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result, error_resp = await _to_thread_or_validate(
            a._get_service(AdminModelPoolService).create_key, payload
        )
        if error_resp is not None:
            return error_resp
        resp = AdminModelKeyResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/model-keys/<uuid:key_id>")
    async def admin_model_key_update(key_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelKeyResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result, error_resp = await _to_thread_or_validate(
            a._get_service(AdminModelPoolService).update_key, key_id, payload
        )
        if error_resp is not None:
            return error_resp
        resp = AdminModelKeyResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/model-keys/<uuid:key_id>")
    async def admin_model_key_delete(key_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_model_pool_service import AdminModelPoolService

        await a._to_thread(
            a._get_service(AdminModelPoolService).delete_key, key_id
        )
        return a._ok_msg("删除模型Key成功")

    @quart_app.post("/admin/model-keys/<uuid:key_id>/status")
    async def admin_model_key_status(key_id):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelKeyResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        status = payload.get("status")
        if not status:
            return a._json_resp(
                code="validate_error",
                message="status不能为空",
                data={"status": ["status不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(AdminModelPoolService).set_key_status, key_id, status
        )
        resp = AdminModelKeyResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/model-tiers")
    async def admin_model_tier_list():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelTierListResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        result = await a._to_thread(
            a._get_service(AdminModelPoolService).list_tier_policies
        )
        resp = AdminModelTierListResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/model-tiers")
    async def admin_model_tier_create():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelTierResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(
            a._get_service(AdminModelPoolService).create_tier_policy, payload
        )
        resp = AdminModelTierResp()
        return a._ok(resp.dump(result))

    @quart_app.put("/admin/model-tiers/<string:tier_code>")
    async def admin_model_tier_update(tier_code):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.schema.admin_model_pool_schema import AdminModelTierResp
        from internal.service.admin_model_pool_service import AdminModelPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(
            a._get_service(AdminModelPoolService).update_tier_policy,
            tier_code,
            payload,
        )
        resp = AdminModelTierResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/model-tiers/<string:tier_code>")
    async def admin_model_tier_delete(tier_code):
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_model_pool_service import AdminModelPoolService

        await a._to_thread(
            a._get_service(AdminModelPoolService).delete_tier_policy, tier_code
        )
        return a._ok_msg("删除档位策略成功")

    # ── 资源定价 / 计费中心（2026-11-06 统一计费）────────────────────────
    @quart_app.get("/admin/model-pool/pricing-resources")
    async def admin_pricing_resources():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_billing_center_service import AdminBillingCenterService

        result = await a._to_thread(
            a._get_service(AdminBillingCenterService).pricing_resources,
            group=(request.args.get("group") or "").strip(),
            kind=(request.args.get("kind") or "").strip(),
            search=(request.args.get("search") or "").strip(),
            start=(request.args.get("start") or "").strip(),
            end=(request.args.get("end") or "").strip(),
        )
        return a._ok(result)

    @quart_app.post("/admin/model-pool/pricing-resources")
    async def admin_pricing_resource_create():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_billing_center_service import AdminBillingCenterService

        payload = await request.get_json(force=True, silent=True) or {}
        result, error_resp = await _to_thread_or_validate(
            a._get_service(AdminBillingCenterService).create_pricing_resource, payload
        )
        if error_resp is not None:
            return error_resp
        return a._ok(result)

    @quart_app.get("/admin/billing-center/summary")
    async def admin_billing_center_summary():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_billing_center_service import AdminBillingCenterService

        result = await a._to_thread(
            a._get_service(AdminBillingCenterService).summary,
            start=(request.args.get("start") or "").strip(),
            end=(request.args.get("end") or "").strip(),
        )
        return a._ok(result)

    @quart_app.get("/admin/billing-center/resources")
    async def admin_billing_center_resources():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_billing_center_service import AdminBillingCenterService

        result = await a._to_thread(
            a._get_service(AdminBillingCenterService).resource_breakdown,
            group=(request.args.get("group") or "").strip(),
            start=(request.args.get("start") or "").strip(),
            end=(request.args.get("end") or "").strip(),
        )
        return a._ok(result)

    @quart_app.get("/admin/billing-center/events")
    async def admin_billing_center_events():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_billing_center_service import AdminBillingCenterService

        result = await a._to_thread(
            a._get_service(AdminBillingCenterService).usage_events,
            group=(request.args.get("group") or "").strip(),
            source_type=(request.args.get("source_type") or "").strip(),
            account_id=(request.args.get("account_id") or "").strip(),
            start=(request.args.get("start") or "").strip(),
            end=(request.args.get("end") or "").strip(),
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        return a._ok(result)

    @quart_app.get("/admin/billing-center/accounts")
    async def admin_billing_center_accounts():
        from app.http import asgi_app as a
        account, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        from internal.service.admin_billing_center_service import AdminBillingCenterService

        result = await a._to_thread(
            a._get_service(AdminBillingCenterService).account_breakdown,
            group=(request.args.get("group") or "").strip(),
            start=(request.args.get("start") or "").strip(),
            end=(request.args.get("end") or "").strip(),
        )
        return a._ok(result)
